# src/codegraphcontext/tools/handlers/management_handlers.py
from typing import Any, Dict, Optional
from dataclasses import asdict
from datetime import datetime
from ...core.jobs import JobManager, JobStatus
from ...core.read_timeout import read_driver
from ...utils.debug_log import debug_log
from ...utils.tool_limits import get_tool_result_limit
from ..code_finder import CodeFinder
from ..graph_builder import GraphBuilder

def list_indexed_repositories(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Tool to list indexed repositories."""
    graph_name = args.get("graph_name")
    try:
        debug_log("Listing indexed repositories.")
        results = code_finder.list_indexed_repositories(graph_name=graph_name)
        return {
            "success": True,
            "repositories": results
        }
    except Exception as e:
        debug_log(f"Error listing indexed repositories: {str(e)}")
        return {"error": f"Failed to list indexed repositories: {str(e)}"}

def delete_repository(graph_builder: GraphBuilder, **args) -> Dict[str, Any]:
    """Tool to delete a repository from the graph."""
    from ...cli.config_manager import is_db_deletion_allowed

    if not is_db_deletion_allowed():
        return {
            "error": (
                "Repository deletion is disabled. Set ALLOW_DB_DELETION=true in "
                "~/.codegraphcontext/.env to enable destructive MCP operations."
            )
        }

    repo_path = args.get("repo_path") or args.get("path") or args.get("repo")

    if not repo_path:
        return {"error": "Repository path is required (repo_path)."}
    repo_path = str(repo_path).strip()
    graph_name = args.get("graph_name")
    try:
        debug_log(f"Deleting repository: {repo_path}")
        if graph_builder.delete_repository_from_graph(repo_path, graph_name=graph_name):
            return {
                "success": True,
                "message": f"Repository '{repo_path}' deleted successfully."
            }
        return {
            "success": False,
            "message": f"Repository '{repo_path}' not found in the graph."
        }
    except Exception as e:
        debug_log(f"Error deleting repository: {str(e)}")
        return {"error": f"Failed to delete repository: {str(e)}"}

def check_job_status(job_manager: JobManager, **args) -> Dict[str, Any]:
    """Tool to check job status"""
    job_id = args.get("job_id")
    if not job_id:
        return {"error": "Job ID is a required argument."}
            
    try:
        job = job_manager.get_job(job_id)
        
        if not job:
            return {
                "success": True, # Return success to avoid generic error wrapper
                "status": "not_found",
                "message": f"Job with ID '{job_id}' not found. The ID may be incorrect or the job may have been cleared after a server restart."
            }
        
        job_dict = asdict(job)
        
        if job.status == JobStatus.RUNNING:
            if job.estimated_time_remaining:
                remaining = job.estimated_time_remaining
                job_dict["estimated_time_remaining_human"] = (
                    f"{int(remaining // 60)}m {int(remaining % 60)}s" 
                    if remaining >= 60 else f"{int(remaining)}s"
                )
            
            if job.start_time:
                elapsed = (datetime.now() - job.start_time).total_seconds()
                job_dict["elapsed_time_human"] = (
                    f"{int(elapsed // 60)}m {int(elapsed % 60)}s" 
                    if elapsed >= 60 else f"{int(elapsed)}s"
                )
        
        elif job.status == JobStatus.COMPLETED and job.start_time and job.end_time:
            duration = (job.end_time - job.start_time).total_seconds()
            job_dict["actual_duration_human"] = (
                f"{int(duration // 60)}m {int(duration % 60)}s" 
                if duration >= 60 else f"{int(duration)}s"
            )
        
        job_dict["start_time"] = job.start_time.strftime("%Y-%m-%d %H:%M:%S")
        if job.end_time:
            job_dict["end_time"] = job.end_time.strftime("%Y-%m-%d %H:%M:%S")
        if job.last_update_time:
            job_dict["last_update_time"] = job.last_update_time.strftime("%Y-%m-%d %H:%M:%S")
        
        job_dict["status"] = job.status.value
        
        return {"success": True, "job": job_dict}
    
    except Exception as e:
        debug_log(f"Error checking job status: {str(e)}")
        return {"error": f"Failed to check job status: {str(e)}"}

def list_jobs(job_manager: JobManager) -> Dict[str, Any]:
    """Tool to list all jobs"""
    try:
        jobs = job_manager.list_jobs()
        
        jobs_data = []
        for job in jobs:
            job_dict = asdict(job)
            # a job's result (an index job's index_summary: counts, files_by_extension,
            # phase_seconds, failed_file_details) is check_job_status' answer; a row only
            # points at it, so the list does not grow with every finished index
            job_dict["result"] = ({"keys": sorted(job.result), "see": "check_job_status"}
                                  if isinstance(job.result, dict) and job.result else None)
            job_dict["status"] = job.status.value
            job_dict["start_time"] = job.start_time.strftime("%Y-%m-%d %H:%M:%S")
            if job.end_time:
                job_dict["end_time"] = job.end_time.strftime("%Y-%m-%d %H:%M:%S")
            if job.last_update_time:
                job_dict["last_update_time"] = job.last_update_time.strftime("%Y-%m-%d %H:%M:%S")
            jobs_data.append(job_dict)
        
        jobs_data.sort(key=lambda x: x["start_time"], reverse=True)
        
        return {"success": True, "jobs": jobs_data, "total_jobs": len(jobs_data)}
    
    except Exception as e:
        debug_log(f"Error listing jobs: {str(e)}")
        return {"error": f"Failed to list jobs: {str(e)}"}


def cancel_job(job_manager: JobManager, **args) -> Dict[str, Any]:
    """Request cooperative cancellation of a background indexing job."""
    job_id = args.get("job_id")
    if not isinstance(job_id, str) or not job_id.strip():
        return {"error": "Job ID is a required argument."}

    job_id = job_id.strip()
    try:
        cancelled = job_manager.cancel_job(job_id)
        job = job_manager.get_job(job_id)

        if job is None:
            return {
                "success": True,
                "job_id": job_id,
                "cancelled": False,
                "cancel_requested": False,
                "status": "not_found",
                "message": (
                    f"Job with ID '{job_id}' not found. The ID may be incorrect "
                    "or the job may have been cleared after a server restart."
                ),
            }

        status = job.status.value
        cancel_requested = bool(job.cancel_requested)

        if cancelled and status == JobStatus.PENDING.value:
            message = f"Cancellation requested for job '{job_id}'. The job was pending and has been marked cancelled."
        elif cancelled and status == JobStatus.CANCELLED.value:
            message = f"Cancellation requested for job '{job_id}'. The job is cancelled."
        elif cancelled:
            message = (
                f"Cancellation requested for job '{job_id}'. "
                "The current indexing phase may finish before cancellation becomes observable."
            )
        elif cancel_requested and status == JobStatus.CANCELLED.value:
            message = f"Job '{job_id}' has already been cancelled."
        elif cancel_requested:
            message = (
                f"Cancellation is already pending for job '{job_id}'. "
                "The current indexing phase may finish before cancellation becomes observable."
            )
        elif status in (JobStatus.COMPLETED.value, JobStatus.FAILED.value):
            message = f"Job '{job_id}' is already terminal and cannot be cancelled."
        else:
            message = f"Job '{job_id}' cannot be cancelled in its current state."

        return {
            "success": True,
            "job_id": job_id,
            "cancelled": cancelled,
            "cancel_requested": cancel_requested,
            "status": status,
            "message": message,
        }
    except Exception as e:
        debug_log(f"Error cancelling job: {str(e)}")
        return {"error": f"Failed to cancel job: {str(e)}"}


def load_bundle(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Tool to load a .cgc bundle into the database."""
    from pathlib import Path
    from ...core.bundle_registry import BundleRegistry
    from ...core.cgc_bundle import CGCBundle
    
    bundle_name = args.get("bundle_name")
    clear_existing = args.get("clear_existing", False)
    graph_name = args.get("graph_name")

    if not bundle_name:
        return {"error": "bundle_name is required"}
    
    try:
        debug_log(f"Loading bundle: {bundle_name}")

        if clear_existing:
            from ...cli.config_manager import is_db_deletion_allowed

            if not is_db_deletion_allowed():
                return {
                    "error": (
                        "Bundle import with clear_existing is disabled. Set "
                        "ALLOW_DB_DELETION=true in ~/.codegraphcontext/.env."
                    )
                }

        from ...utils.path_sandbox import is_path_allowed, sanitize_bundle_filename, is_safe_download_url

        def _ensure_allowed_bundle_path(candidate: Path) -> Optional[Dict[str, Any]]:
            resolved = candidate.resolve()
            if not is_path_allowed(resolved):
                return {
                    "error": (
                        f"Bundle path '{resolved}' is outside allowed roots. "
                        "Use a bundle under the workspace or CGC_ALLOWED_ROOTS."
                    )
                }
            return None

        bundle_path = Path(bundle_name).resolve()
        sandbox_error = _ensure_allowed_bundle_path(bundle_path)
        if sandbox_error:
            return sandbox_error

        # If it doesn't exist as-is, try with .cgc extension
        if not bundle_path.exists() and not str(bundle_name).endswith('.cgc'):
            bundle_path = Path(f"{bundle_name}.cgc").resolve()
            sandbox_error = _ensure_allowed_bundle_path(bundle_path)
            if sandbox_error:
                return sandbox_error

        if not bundle_path.exists():
            # Try to download from registry
            debug_log(f"Bundle {bundle_name} not found locally, checking registry...")
            download_url, bundle_meta, error = BundleRegistry.find_bundle_download_info(bundle_name)
            
            if not download_url:
                return {"error": f"Bundle not found locally or in registry: {bundle_name}. {error}"}
            
            if not is_safe_download_url(download_url):
                return {"error": f"Refusing to download bundle from untrusted URL: {download_url}"}

            filename = sanitize_bundle_filename(
                bundle_meta.get('bundle_name', f"{bundle_name}.cgc"),
                default=f"{bundle_name}.cgc",
            )
            target_path = (Path.cwd() / filename).resolve()
            sandbox_error = _ensure_allowed_bundle_path(target_path)
            if sandbox_error:
                return sandbox_error

            debug_log(f"Downloading bundle to {target_path}...")
            try:
                BundleRegistry.download_file(download_url, target_path)
                bundle_path = target_path
                debug_log(f"Successfully downloaded to {bundle_path}")
            except Exception as e:
                return {"error": f"Failed to download bundle: {str(e)}"}
            
            # Verify the downloaded file exists
            if not bundle_path.exists():
                return {"error": f"Download completed but file not found at {bundle_path}"}

        # Load the bundle using CGCBundle core class
        bundle = CGCBundle(code_finder.db_manager)
        success, message = bundle.import_from_bundle(
            bundle_path=bundle_path,
            clear_existing=clear_existing,
            graph_name=graph_name
        )
        
        if success:
            stats = {}
            # Parse simple stats from message if possible, or just return success
            if "Nodes:" in message:
                import re as _re
                nodes_match = _re.search(r'Nodes:\s*(\d+)', message)
                edges_match = _re.search(r'Edges:\s*(\d+)', message)
                if nodes_match:
                    stats["nodes"] = int(nodes_match.group(1))
                if edges_match:
                    stats["edges"] = int(edges_match.group(1))

            return {
                "success": True,
                "message": message,
                "stats": stats
            }
        else:
             return {"error": message}

    except Exception as e:
        debug_log(f"Error loading bundle: {str(e)}")
        return {"error": f"Failed to load bundle: {str(e)}"}


def search_registry_bundles(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Tool to search for bundles in the registry."""
    from ...core.bundle_registry import BundleRegistry
    
    query = args.get("query", "").lower()
    unique_only = args.get("unique_only", False)
    
    try:
        debug_log(f"Searching registry for: {query}")

        bundles = BundleRegistry.fetch_available_bundles()

        if not bundles:
            return {
                "success": True,
                "bundles": [],
                "total": 0,
                "message": "No bundles found in registry",
            }
        
        # Filter by query if provided
        if query:
            filtered_bundles = []
            for bundle in bundles:
                name = bundle.get('name', '').lower()
                repo = bundle.get('repo', '').lower()
                full_name = bundle.get('full_name', '').lower()
                
                if query in name or query in repo or query in full_name:
                    filtered_bundles.append(bundle)
            bundles = filtered_bundles
        
        # If unique_only, keep only most recent version per package
        if unique_only:
            unique_bundles = {}
            for bundle in bundles:
                base_name = bundle.get('name', 'unknown')
                if base_name not in unique_bundles:
                    unique_bundles[base_name] = bundle
                else:
                    current_time = bundle.get('generated_at', '')
                    existing_time = unique_bundles[base_name].get('generated_at', '')
                    if current_time > existing_time:
                        unique_bundles[base_name] = bundle
            bundles = list(unique_bundles.values())
        
        # Sort by name
        bundles.sort(key=lambda b: (b.get('name', ''), b.get('full_name', '')))

        limit = get_tool_result_limit("search_registry_bundles")
        truncated = False
        if limit and len(bundles) > limit:
            bundles = bundles[:limit]
            truncated = True

        response = {
            "success": True,
            "bundles": bundles,
            "total": len(bundles),
            "query": query if query else "all",
            "unique_only": unique_only,
        }
        if truncated:
            response["result_limit"] = limit
            response["truncated"] = True
        return response
    
    except Exception as e:
        from ...core.bundle_registry import RegistryUnavailableError
        if isinstance(e, RegistryUnavailableError):
            return {
                "success": False,
                "error": str(e),
                "message": "Bundle registry unreachable — internet connection required.",
            }
        debug_log(f"Error searching registry: {str(e)}")
        return {"error": f"Failed to search registry: {str(e)}"}


def get_repository_stats(code_finder: CodeFinder, **args) -> Dict[str, Any]:
    """Tool to get statistics about indexed repositories."""
    from pathlib import Path
    
    repo_path = args.get("repo_path")
    graph_name = args.get("graph_name")

    try:
        debug_log(f"Getting stats for: {repo_path or 'all repositories'}")

        with read_driver(code_finder.db_manager, graph_name).session() as session:
            if repo_path:
                # Stats for specific repository
                repo_path_obj = Path(repo_path).resolve().as_posix()
                
                # Check if repository exists
                repo_query = """
                MATCH (r:Repository {path: $path})
                RETURN r
                """
                result = session.run(repo_query, path=repo_path_obj)
                if not result.single():
                    return {
                        "success": False,
                        "error": f"Repository not found: {repo_path_obj}"
                    }
                
                # 1. Files
                file_query = "MATCH (r:Repository {path: $path})-[:CONTAINS*]->(f:File) RETURN count(DISTINCT f) as c"
                file_count = session.run(file_query, path=repo_path_obj).single()["c"]
                
                # 2. Functions
                func_query = "MATCH (r:Repository {path: $path})-[:CONTAINS*]->(func:Function) RETURN count(DISTINCT func) as c"
                func_count = session.run(func_query, path=repo_path_obj).single()["c"]
                
                # 3. Classes
                class_query = "MATCH (r:Repository {path: $path})-[:CONTAINS*]->(cls:Class) RETURN count(DISTINCT cls) as c"
                class_count = session.run(class_query, path=repo_path_obj).single()["c"]
                
                # 4. Modules (imported)
                module_query = "MATCH (r:Repository {path: $path})-[:CONTAINS*]->(f:File)-[:IMPORTS]->(m:Module) RETURN count(DISTINCT m) as c"
                module_count = session.run(module_query, path=repo_path_obj).single()["c"]
                
                return {
                    "success": True,
                    "repository": repo_path_obj,
                    "stats": {
                        "files": file_count,
                        "functions": func_count,
                        "classes": class_count,
                        "modules": module_count
                    }
                }
            else:
                # Overall database stats
                repo_count = session.run("MATCH (r:Repository) RETURN count(r) as c").single()["c"]
                
                if repo_count > 0:
                    file_count = session.run("MATCH (f:File) RETURN count(f) as c").single()["c"]
                    func_count = session.run("MATCH (func:Function) RETURN count(func) as c").single()["c"]
                    class_count = session.run("MATCH (cls:Class) RETURN count(cls) as c").single()["c"]
                    module_count = session.run("MATCH (m:Module) RETURN count(m) as c").single()["c"]
                    
                    return {
                        "success": True,
                        "stats": {
                            "repositories": repo_count,
                            "files": file_count,
                            "functions": func_count,
                            "classes": class_count,
                            "modules": module_count
                        }
                    }
                else:
                    return {
                        "success": True,
                        "stats": {},
                        "message": "No data indexed yet"
                    }
    
    except Exception as e:
        debug_log(f"Error getting stats: {str(e)}")
        return {"error": f"Failed to get stats: {str(e)}"}


def list_graphs(db_manager, **args) -> Dict[str, Any]:
    """Tool to list all available graphs in the FalkorDB instance."""
    try:
        if hasattr(db_manager, 'list_graphs'):
            graphs = db_manager.list_graphs()
            return {
                "success": True,
                "graphs": graphs,
                "total": len(graphs)
            }
        else:
            return {
                "success": True,
                "graphs": [],
                "message": "list_graphs is not supported by this database backend"
            }
    except Exception as e:
        debug_log(f"Error listing graphs: {str(e)}")
        return {"error": f"Failed to list graphs: {str(e)}"}
