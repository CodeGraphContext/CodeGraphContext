// api/publish.ts
// Handles open-access client-side bundle publishing to the Hugging Face registry
// Supports both a legacy single-stage binary POST flow (up to 4.5MB limit)
// and a robust two-stage direct-to-S3 LFS handshake/commit flow (up to 100MB+).

import JSZip from 'jszip';
import crypto from 'crypto';
import {
    isValidBundleLabel,
    isValidBundleSize,
    isValidCommitSha,
    isValidSha256,
    parseGitHubRepo,
    toBranchLabel,
} from '../server/security.js';

const MAX_COMMIT_ATTEMPTS = 4;

/** The registry cannot be updated safely right now. Nothing was written, so trying again later is fine. */
class RegistryUnavailableError extends Error {}

/** Fetch from the registry, treating everything but a success (or an `allowed` status) as an error. */
async function registryGet(url: string, hfToken: string, allowed?: number): Promise<Response> {
    let response: Response;
    try {
        response = await fetch(url, { headers: { 'Authorization': `Bearer ${hfToken}` } });
    } catch (err: any) {
        throw new RegistryUnavailableError(`The registry could not be reached: ${err.message}`);
    }
    if (!response.ok && response.status !== allowed) {
        throw new RegistryUnavailableError(`The registry returned status ${response.status}`);
    }
    return response;
}

async function readJson(response: Response, what: string): Promise<any> {
    try {
        return await response.json();
    } catch {
        throw new RegistryUnavailableError(`${what} could not be read`);
    }
}

/**
 * Return the manifest and the revision it was read from.
 *
 * The manifest lists every published bundle and is rewritten as a whole, so this
 * throws unless it was read completely or the registry is confirmed to be new.
 * scripts/publish_bundle.py follows the same rules; keep the two in step.
 */
async function fetchManifest(hfRepo: string, hfToken: string): Promise<{ manifest: any; revision: string }> {
    const api = `https://huggingface.co/api/datasets/${hfRepo}`;
    const revision = (await readJson(await registryGet(`${api}/revision/main`, hfToken), 'The registry revision'))?.sha;
    if (typeof revision !== 'string' || !/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(revision)) {
        throw new RegistryUnavailableError('The registry revision could not be read');
    }

    const response = await registryGet(
        `https://huggingface.co/datasets/${hfRepo}/raw/${revision}/manifest.json`, hfToken, 404
    );
    if (response.status === 404) {
        // Only the file listing can tell a new registry from one that we failed to read
        const listing = await registryGet(`${api}/tree/${revision}`, hfToken);
        const files = await readJson(listing, 'The registry file list');
        const isComplete = Array.isArray(files) && !/rel="?next/.test(listing.headers.get('link') || '');
        if (!isComplete || files.some((file: any) => ['manifest.json', 'bundles'].includes(file?.path))) {
            throw new RegistryUnavailableError('The registry manifest is missing');
        }
        return { manifest: { bundles: [] }, revision };
    }

    const manifest = await readJson(response, 'The registry manifest');
    if (!Array.isArray(manifest?.bundles)) {
        throw new RegistryUnavailableError('The registry manifest does not have the expected structure');
    }
    return { manifest, revision };
}

/** Return a copy of the manifest with the entry added, replacing an older one for the same repository and version. */
function mergeEntry(manifest: any, entry: any) {
    const others = manifest.bundles.filter(
        (b: any) => !(String(b?.repo).toLowerCase() === entry.repo.toLowerCase() && b.version === entry.version)
    );
    return { ...manifest, bundles: [...others, entry] };
}

/** Commit the uploaded bundle and its manifest entry together, starting over if the registry changed in between. */
async function commitBundle(hfRepo: string, hfToken: string, entry: any, lfsFile: any): Promise<void> {
    for (let attempt = 1; attempt <= MAX_COMMIT_ATTEMPTS; attempt++) {
        const { manifest, revision } = await fetchManifest(hfRepo, hfToken);
        const content = Buffer.from(JSON.stringify(mergeEntry(manifest, entry), null, 2)).toString('base64');

        // Same request as huggingface_hub sends. With `parentCommit`, the registry
        // answers 412 if anything was committed after the revision we read.
        const operations = [
            {
                key: 'header',
                value: {
                    summary: `Publish ${entry.repo} (v${entry.version}) via CGC Open-Access Web Proxy`,
                    description: '',
                    parentCommit: revision
                }
            },
            { key: 'lfsFile', value: lfsFile },
            { key: 'file', value: { path: 'manifest.json', content, encoding: 'base64' } }
        ];
        const response = await fetch(`https://huggingface.co/api/datasets/${hfRepo}/commit/main`, {
            method: 'POST',
            headers: {
                'Authorization': `Bearer ${hfToken}`,
                'Content-Type': 'application/x-ndjson'
            },
            body: operations.map(operation => JSON.stringify(operation)).join('\n')
        });

        if (response.ok) {
            return;
        }
        if (response.status !== 412) {
            throw new Error(`Hugging Face API commit failed: ${await response.text()}`);
        }
        if (attempt < MAX_COMMIT_ATTEMPTS) {
            await new Promise(resolve => setTimeout(resolve, attempt * 500));
        }
    }
    throw new RegistryUnavailableError('The registry kept changing while publishing');
}

export default async function handler(req: any, res: any) {
    if (req.method !== 'POST') {
        res.setHeader('Allow', 'POST');
        return res.status(405).json({ error: `Method ${req.method} not allowed` });
    }

    try {
        const contentType = req.headers['content-type'] || '';
        const isJson = contentType.includes('application/json');

        let repo = '';
        let version = '';
        let stage = '';
        let sha256 = '';
        let size = 0;
        let bundleMetadata: any = {};
        let fileBuffer = Buffer.alloc(0);

        if (isJson) {
            // Read JSON body
            const chunks: Buffer[] = [];
            for await (const chunk of req) {
                chunks.push(chunk);
            }
            const jsonText = Buffer.concat(chunks).toString('utf-8');
            let body: any = {};
            try {
                body = JSON.parse(jsonText);
            } catch (err) {
                return res.status(400).json({ error: "Invalid JSON body payload." });
            }
            if (!body || typeof body !== 'object') {
                return res.status(400).json({ error: "Invalid JSON body payload." });
            }

            repo = body.repo;
            version = body.version;
            stage = String(req.headers['x-publish-stage'] || body.stage || '').toLowerCase();
            sha256 = body.sha256;
            size = body.size;
            bundleMetadata = body.bundleMetadata;

            if (!stage || !['handshake', 'commit'].includes(stage)) {
                return res.status(400).json({ error: "Invalid or missing 'X-Publish-Stage' header. Expected 'handshake' or 'commit'." });
            }
            if (!sha256 || !size) {
                return res.status(400).json({ error: "SHA256 hash and file size are required for the two-stage flow." });
            }
            if (!isValidSha256(sha256)) {
                return res.status(400).json({ error: "Invalid SHA256 hash. Expected 64 lowercase hexadecimal characters." });
            }
            if (!isValidBundleSize(size)) {
                return res.status(400).json({ error: "Invalid file size. Expected a number of bytes, at most 512MB." });
            }
        } else {
            // Legacy direct binary payload stream
            repo = req.query.repo || '';
            version = req.query.version || '';
            
            const chunks: Buffer[] = [];
            let receivedBytes = 0;
            const MAX_SIZE = 100 * 1024 * 1024; // 100MB limit for legacy (though Vercel limits to 4.5MB)

            for await (const chunk of req) {
                receivedBytes += chunk.length;
                if (receivedBytes > MAX_SIZE) {
                    return res.status(413).json({ error: "Payload too large. Maximum allowed size is 100MB." });
                }
                chunks.push(chunk);
            }
            fileBuffer = Buffer.concat(chunks);

            if (fileBuffer.length === 0) {
                return res.status(400).json({ error: "Request body is empty." });
            }

            // structural archive validation
            let zip;
            try {
                zip = await JSZip.loadAsync(fileBuffer);
            } catch (zipErr) {
                return res.status(400).json({ error: "Invalid bundle file. Must be a valid zip archive." });
            }

            const nodesFile = zip.file("nodes.jsonl");
            const edgesFile = zip.file("edges.jsonl");
            const metadataFile = zip.file("metadata.json");

            if (!nodesFile || !edgesFile || !metadataFile) {
                return res.status(400).json({
                    error: "Invalid CGC bundle structure. Archive must contain nodes.jsonl, edges.jsonl, and metadata.json."
                });
            }

            try {
                const metadataText = await metadataFile.async("text");
                bundleMetadata = JSON.parse(metadataText);
            } catch (metaErr) {
                console.warn("[Publish API] Failed to parse metadata.json in bundle:", metaErr);
            }
        }

        // Clean repository name (extract owner/repo from URL or path)
        if (!repo || typeof repo !== 'string') {
            return res.status(400).json({ error: "Repository parameter is required." });
        }

        // Everything below only uses the parsed owner and name, never the input
        const repository = parseGitHubRepo(repo.trim());
        if (!repository) {
            return res.status(400).json({ error: "Invalid repository format. Expected 'owner/repo' or a GitHub URL." });
        }
        const { owner, repo: repoName } = repository;
        repo = `${owner}/${repoName}`;

        if (!version || typeof version !== 'string') {
            return res.status(400).json({ error: "Version parameter is required." });
        }
        version = version.trim();
        if (!isValidBundleLabel(version)) {
            return res.status(400).json({ error: "Invalid version. Use letters, digits, '.', '_' and '-' only." });
        }

        // The metadata comes from the client too, also when it was read from the archive
        const branch = toBranchLabel(bundleMetadata?.branch || 'main');
        if (!branch) {
            return res.status(400).json({ error: "Invalid branch name in the bundle metadata." });
        }
        const commit = bundleMetadata?.commit || bundleMetadata?.version || version;
        if (!(bundleMetadata?.commit ? isValidCommitSha(commit) : isValidBundleLabel(commit))) {
            return res.status(400).json({ error: "Invalid commit or version in the bundle metadata." });
        }

        // Build standard paths and filenames
        const cleanCommit = commit.length === 40 && isValidCommitSha(commit) ? commit.substring(0, 7) : commit;
        const finalBundleName = `${owner}__${repoName}__${branch}__${cleanCommit}.cgc.base64`;
        const bundleFilename = `bundles/${finalBundleName}`;
        // Files of server-indexed bundles start with "cgc__"; an upload must not get the same name
        if (finalBundleName.startsWith('cgc__')) {
            return res.status(400).json({ error: "The owner name 'cgc' is reserved." });
        }
        if (finalBundleName.length > 255) {
            return res.status(400).json({ error: "The repository, branch and version names are too long for a file name." });
        }

        // 3. Verify public GitHub repository exists (done for handshake stage or legacy flow)
        if (stage === 'handshake' || !isJson) {
            try {
                const token = process.env.GITHUB_TOKEN;
                const useToken = token && !token.startsWith("your-") && !token.includes("token");
                const ghRes = await fetch(`https://api.github.com/repos/${repo}`, {
                    headers: {
                        'Accept': 'application/vnd.github.v3+json',
                        'User-Agent': 'CodeGraphContext-Registry-Proxy',
                        ...(useToken && {
                            'Authorization': `token ${token}`
                        })
                    }
                });

                if (!ghRes.ok) {
                    if (ghRes.status === 404) {
                        return res.status(404).json({ error: `Repository '${repo}' was not found on GitHub or is private.` });
                    }
                    throw new Error(`GitHub API returned status ${ghRes.status}`);
                }

                const ghData = await ghRes.json();
                if (ghData.private) {
                    return res.status(400).json({ error: `Repository '${repo}' is private. Only public repositories can be published.` });
                }
            } catch (err: any) {
                console.error('GitHub Verification Error:', err);
                return res.status(500).json({ error: "Failed to verify repository on GitHub.", details: err.message });
            }
        }

        // 4. Connect to Hugging Face Registry
        const hfRepo = process.env.HF_REGISTRY_REPO || 'codegraphcontext/registry';
        const hfToken = process.env.HF_ADMIN_WRITE_TOKEN;

        if (!hfToken) {
            return res.status(500).json({ error: "Registry write credentials are not configured on the server." });
        }

        // ----------------- STAGE: HANDSHAKE -----------------
        if (stage === 'handshake') {
            const lfsUrl = `https://huggingface.co/datasets/${hfRepo}.git/info/lfs/objects/batch`;
            const lfsRes = await fetch(lfsUrl, {
                method: 'POST',
                headers: {
                    'Accept': 'application/vnd.git-lfs+json',
                    'Content-Type': 'application/vnd.git-lfs+json',
                    'Authorization': `Bearer ${hfToken}`
                },
                body: JSON.stringify({
                    operation: 'upload',
                    transfers: ['basic'],
                    ref: { name: 'refs/heads/main' },
                    objects: [{ oid: sha256, size }]
                })
            });

            if (!lfsRes.ok) {
                const lfsErr = await lfsRes.text();
                throw new Error(`Hugging Face LFS handshake failed: ${lfsErr}`);
            }

            const lfsData = await lfsRes.json();
            const obj = lfsData.objects?.[0];
            if (!obj || obj.error) {
                throw new Error(`Hugging Face LFS handshake rejected the file: ${obj?.error?.message || 'Unknown object error'}`);
            }

            const uploadAction = obj.actions?.upload;
            if (uploadAction) {
                return res.status(200).json({
                    success: true,
                    uploadRequired: true,
                    uploadUrl: uploadAction.href,
                    uploadHeaders: uploadAction.header || {}
                });
            } else {
                return res.status(200).json({
                    success: true,
                    uploadRequired: false,
                    message: "Bundle already uploaded to LFS storage."
                });
            }
        }

        // ----------------- STAGE: COMMIT or LEGACY FLOW -----------------
        if (!isJson) {
            // Legacy single-stage flow: calculates hashes and uploads LFS binary inline
            const base64Cgc = fileBuffer.toString('base64');
            const base64CgcBuffer = Buffer.from(base64Cgc, 'utf-8');
            const legacySha256 = crypto.createHash('sha256').update(base64CgcBuffer).digest('hex');
            const legacySize = base64CgcBuffer.length;

            const lfsUrl = `https://huggingface.co/datasets/${hfRepo}.git/info/lfs/objects/batch`;
            const lfsRes = await fetch(lfsUrl, {
                method: 'POST',
                headers: {
                    'Accept': 'application/vnd.git-lfs+json',
                    'Content-Type': 'application/vnd.git-lfs+json',
                    'Authorization': `Bearer ${hfToken}`
                },
                body: JSON.stringify({
                    operation: 'upload',
                    transfers: ['basic'],
                    ref: { name: 'refs/heads/main' },
                    objects: [{ oid: legacySha256, size: legacySize }]
                })
            });

            if (!lfsRes.ok) {
                throw new Error(`Hugging Face LFS handshake failed`);
            }

            const lfsData = await lfsRes.json();
            const obj = lfsData.objects?.[0];
            if (obj?.actions?.upload) {
                const upload = obj.actions.upload;
                const putRes = await fetch(upload.href, {
                    method: 'PUT',
                    headers: { ...upload.header },
                    body: base64CgcBuffer
                });
                if (!putRes.ok) {
                    throw new Error(`Hugging Face LFS PUT upload failed`);
                }
            }

            sha256 = legacySha256;
            size = legacySize;
        }

        const newEntry = {
            name: repoName,
            repo: repo,
            bundle_name: finalBundleName,
            version: version,
            commit: cleanCommit,
            // `size` counts base64 characters, four for every three bytes of the bundle
            size: `${(size * 3 / 4 / 1024 / 1024).toFixed(2)}MB`,
            download_url: `https://huggingface.co/datasets/${hfRepo}/resolve/main/${bundleFilename}`,
            generated_at: new Date().toISOString(),
            source: 'web-upload'
        };
        await commitBundle(hfRepo, hfToken, newEntry, { path: bundleFilename, algo: 'sha256', oid: sha256, size });

        return res.status(200).json({
            success: true,
            message: "Successfully published to the public registry!",
            entry: newEntry
        });

    } catch (err: any) {
        console.error('Publishing Exception:', err);
        if (err instanceof RegistryUnavailableError) {
            return res.status(503).json({
                error: "The registry cannot be updated right now, so nothing was published. Please try again later.",
                details: err.message
            });
        }
        return res.status(500).json({
            error: "Failed to publish bundle to the registry.",
            details: err.message
        });
    }
}
