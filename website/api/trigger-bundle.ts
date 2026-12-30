// api/trigger-bundle.ts
// Triggers the on-demand bundle generation GitHub Actions workflow

import {
    checkRateLimit,
    checkRepoCooldown,
    getActiveRepoJob,
    getClientIp,
    isAllowedOrigin,
    isAuthorizedRequest,
    isValidEmail,
    markRepoJobActive,
    normalizeRepoKey,
    parseGitHubRepoUrl,
    setRepoCooldown,
} from '../server/security.js';
import { findNewestBundle } from '../server/registry.js';

export default async function handler(req: any, res: any) {
    // Only allow POST requests
    if (req.method !== 'POST') {
        return res.status(405).json({ error: 'Method not allowed' });
    }

    // Basic request hardening
    const origin = req.headers?.origin || req.headers?.referer;
    if (!isAllowedOrigin(origin)) {
        return res.status(403).json({
            error: 'Forbidden origin'
        });
    }

    if (!isAuthorizedRequest(req)) {
        return res.status(401).json({
            error: 'Unauthorized request'
        });
    }

    const contentType = req.headers?.['content-type'] || '';
    if (typeof contentType === 'string' && !contentType.includes('application/json')) {
        return res.status(415).json({ error: 'Content-Type must be application/json' });
    }

    const clientIp = getClientIp(req);
    const rateLimitResult = checkRateLimit(clientIp);
    if (!rateLimitResult.allowed) {
        res.setHeader('Retry-After', String(rateLimitResult.retryAfterSeconds));
        return res.status(429).json({
            error: 'Rate limit exceeded. Please retry later.',
            retry_after_seconds: rateLimitResult.retryAfterSeconds
        });
    }

    if (!process.env.GITHUB_TOKEN) {
        return res.status(503).json({
            error: 'Bundle generation service is not configured'
        });
    }

    const { repoUrl, email: rawEmail } = req.body ?? {};

    // Validate input
    if (!repoUrl) {
        return res.status(400).json({ error: 'Repository URL is required' });
    }

    // Surrounding whitespace from a paste is fine; everything else must match exactly
    const repository = parseGitHubRepoUrl(typeof repoUrl === 'string' ? repoUrl.trim() : repoUrl);
    if (!repository) {
        return res.status(400).json({
            error: 'Invalid GitHub URL format. Expected: https://github.com/owner/repo'
        });
    }

    const email = typeof rawEmail === 'string' ? rawEmail.trim() : (rawEmail ?? '');
    if (email !== '' && !isValidEmail(email)) {
        return res.status(400).json({ error: 'Invalid email address' });
    }

    const { owner, repo } = repository;
    const normalizedRepo = normalizeRepoKey(owner, repo);

    // Avoid duplicate or abusive triggers for the same repository
    const existingActiveJob = getActiveRepoJob(normalizedRepo);
    if (existingActiveJob) {
        return res.status(202).json({
            status: 'processing',
            message: 'A bundle generation request is already in progress for this repository',
            repository: normalizedRepo,
            run_id: existingActiveJob.runId,
            run_url: existingActiveJob.runUrl
        });
    }

    const cooldownCheck = checkRepoCooldown(normalizedRepo);
    if (!cooldownCheck.allowed) {
        res.setHeader('Retry-After', String(cooldownCheck.retryAfterSeconds));
        return res.status(429).json({
            error: 'This repository was recently queued. Please wait before retrying.',
            retry_after_seconds: cooldownCheck.retryAfterSeconds
        });
    }

    try {
        // Check if repository exists
        const repoCheckResponse = await fetch(`https://api.github.com/repos/${owner}/${repo}`);

        if (!repoCheckResponse.ok) {
            if (repoCheckResponse.status === 404) {
                return res.status(404).json({ error: 'Repository not found or is private' });
            }
            throw new Error('Failed to verify repository');
        }

        const repoData = await repoCheckResponse.json();

        // Check repository size (warn if > 1GB)
        const sizeInMB = repoData.size / 1024;
        if (sizeInMB > 1000) {
            return res.status(400).json({
                error: `Repository is too large (${sizeInMB.toFixed(0)}MB). Maximum supported size is 1GB.`,
                size_mb: sizeInMB
            });
        }

        // Check if bundle already exists in manifest
        try {
            const hfRepo = process.env.HF_REGISTRY_REPO || 'codegraphcontext/registry';
            const manifestResponse = await fetch(
                `https://huggingface.co/datasets/${hfRepo}/raw/main/manifest.json`
            );

            if (manifestResponse.ok) {
                const manifest = await manifestResponse.json();
                const existingBundle: any = findNewestBundle(manifest, `${owner}/${repo}`);

                if (existingBundle) {
                    // Bundle already exists, return it
                    return res.status(200).json({
                        status: 'exists',
                        message: 'Bundle already exists',
                        bundle: existingBundle,
                        download_url: existingBundle.download_url
                    });
                }
            }
        } catch (err) {
            // Manifest doesn't exist yet, continue
            console.log('Manifest not found, will create new bundle');
        }

        // Trigger GitHub Actions workflow
        const workflowResponse = await fetch(
            `https://api.github.com/repos/${process.env.GITHUB_REPOSITORY || 'CodeGraphContext/CodeGraphContext'}/actions/workflows/generate-bundle-on-demand.yml/dispatches`,
            {
                method: 'POST',
                headers: {
                    'Authorization': `token ${process.env.GITHUB_TOKEN}`,
                    'Content-Type': 'application/json',
                    'Accept': 'application/vnd.github.v3+json'
                },
                body: JSON.stringify({
                    ref: 'main',
                    inputs: {
                        repo_url: repository.url,
                        repo_owner: owner,
                        repo_name: repo,
                        email: email
                    }
                })
            }
        );

        if (!workflowResponse.ok) {
            const errorData = await workflowResponse.text();
            console.error('GitHub API Error:', errorData);
            throw new Error(`Failed to trigger workflow: ${workflowResponse.statusText}`);
        }

        // Mark repository as active and apply cooldown to prevent rapid re-triggers
        setRepoCooldown(normalizedRepo);
        markRepoJobActive(normalizedRepo);

        // Get the latest workflow run ID (we just triggered it)
        // Wait a bit for GitHub to register the run
        await new Promise(resolve => setTimeout(resolve, 2000));

        const runsResponse = await fetch(
            `https://api.github.com/repos/${process.env.GITHUB_REPOSITORY || 'CodeGraphContext/CodeGraphContext'}/actions/workflows/generate-bundle-on-demand.yml/runs?per_page=1`,
            {
                headers: {
                    'Authorization': `token ${process.env.GITHUB_TOKEN}`,
                    'Accept': 'application/vnd.github.v3+json'
                }
            }
        );

        let runId = null;
        let runUrl = null;

        if (runsResponse.ok) {
            const runsData = await runsResponse.json();
            if (runsData.workflow_runs && runsData.workflow_runs.length > 0) {
                runId = runsData.workflow_runs[0].id;
                runUrl = runsData.workflow_runs[0].html_url;
                markRepoJobActive(normalizedRepo, runId, runUrl);
            }
        }

        console.log(`Triggered bundle build for repo: ${owner}/${repo} with email notification: ${email || 'none'}`);

        return res.status(202).json({
            status: 'triggered',
            message: email 
                ? `Bundle generation started. We will email you at ${email} once completed!`
                : 'Bundle generation started',
            repository: `${owner}/${repo}`,
            repo_size_mb: sizeInMB.toFixed(2),
            estimated_time: '5-10 minutes',
            run_id: runId,
            run_url: runUrl,
            status_url: `/api/bundle-status?repo=${owner}/${repo}`,
            email_registered: !!email
        });

    } catch (err: any) {
        console.error('Error triggering bundle generation:', err);
        return res.status(500).json({
            error: 'Failed to trigger bundle generation',
            details: err.message
        });
    }
}
