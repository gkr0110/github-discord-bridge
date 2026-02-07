import os
import json
import logging
import hmac
import hashlib
import uuid
import time
import re
from typing import Dict, Any, Optional, Callable
from collections import defaultdict

# Try to import yaml for config file support
try:
    import yaml
    HAS_YAML = True
except ImportError:
    HAS_YAML = False

import requests
from flask import Flask, request, jsonify

app = Flask(__name__)

# ============================================================================
# CONSTANTS & CONFIGURATION
# ============================================================================

# Webhook environment variable mapping
WEBHOOK_CONFIG = {
    "dev": "DISCORD_WEBHOOK_DEV",
    "alerts": "DISCORD_WEBHOOK_ALERTS",
    "announcements": "DISCORD_WEBHOOK_ANNOUNCEMENTS"
}

# GitHub secret for webhook verification
GITHUB_SECRET = os.environ.get("GITHUB_WEBHOOK_SECRET", "")

# Rate limiting settings
RATE_LIMIT_REQUESTS = 100  # requests per window
RATE_LIMIT_WINDOW = 300  # seconds (5 minutes)

# Retry settings
RETRY_MAX_ATTEMPTS = 3
RETRY_BASE_DELAY = 1  # seconds

# Color scheme for different event types
COLOR_SCHEME = {
    "pull_request": 0x3498db,    # Blue
    "push": 0x2ecc71,            # Green
    "issues": 0xe74c3c,          # Red
    "release": 0xf1c40f,         # Yellow
    "discussion": 0x9b59b6,      # Purple
    "pull_request_review": 0xf39c12,  # Orange
    "workflow_run": 0x1abc9c,    # Teal
    "repository": 0x34495e,      # Dark gray
}

# ============================================================================
# LOGGING & METRICS
# ============================================================================

# Configure structured logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Metrics tracking
metrics = {
    "total_events": 0,
    "successful_sends": 0,
    "failed_sends": 0,
    "filtered_events": 0,
    "signature_failures": 0,
    "events_by_type": defaultdict(int),
    "start_time": time.time()
}

def log_with_request_id(level: str, message: str, request_id: str = ""):
    """Log with request ID for traceability."""
    prefix = f"[{request_id}]" if request_id else ""
    full_message = f"{prefix} {message}" if prefix else message
    getattr(logger, level)(full_message)

# ============================================================================
# CONFIGURATION LOADING
# ============================================================================

CONFIG = {}

def load_config():
    """Load configuration from discord-bridge.yml if it exists."""
    global CONFIG
    config_path = "discord-bridge.yml"
    
    if not HAS_YAML:
        logger.info("PyYAML not installed, skipping config file support")
        CONFIG = {}
        return
    
    if os.path.exists(config_path):
        try:
            with open(config_path, "r") as f:
                CONFIG = yaml.safe_load(f) or {}
                logger.info(f"Loaded configuration from {config_path}")
        except Exception as e:
            logger.error(f"Failed to load config: {e}")
            CONFIG = {}
    else:
        CONFIG = {}

def get_config_for_event(event_type: str) -> Optional[Dict[str, Any]]:
    """Get configuration for a specific event type."""
    if not CONFIG or "events" not in CONFIG:
        return None
    return CONFIG["events"].get(event_type)

# ============================================================================
# RATE LIMITING
# ============================================================================

ip_request_log = defaultdict(list)

def is_rate_limited(ip: str) -> bool:
    """Check if an IP has exceeded rate limit."""
    now = time.time()
    cutoff = now - RATE_LIMIT_WINDOW
    
    # Remove old requests outside the window
    ip_request_log[ip] = [req_time for req_time in ip_request_log[ip] if req_time > cutoff]
    
    if len(ip_request_log[ip]) >= RATE_LIMIT_REQUESTS:
        return True
    
    ip_request_log[ip].append(now)
    return False

# ============================================================================
# WEBHOOK VERIFICATION
# ============================================================================

def verify_webhook_signature(payload_body: bytes, signature: str) -> bool:
    """Verify GitHub webhook signature using HMAC-SHA256."""
    if not GITHUB_SECRET:
        logger.warning("GITHUB_WEBHOOK_SECRET not set, skipping signature verification")
        return True
    
    try:
        expected_signature = "sha256=" + hmac.new(
            GITHUB_SECRET.encode(),
            payload_body,
            hashlib.sha256
        ).hexdigest()
        
        return hmac.compare_digest(signature, expected_signature)
    except Exception as e:
        logger.error(f"Signature verification error: {e}")
        return False

# ============================================================================
# RETRY LOGIC
# ============================================================================

def retry_with_backoff(func: Callable, *args, **kwargs) -> bool:
    """Retry a function with exponential backoff."""
    delay = RETRY_BASE_DELAY
    last_exception = None
    
    for attempt in range(RETRY_MAX_ATTEMPTS):
        try:
            return func(*args, **kwargs)
        except requests.exceptions.RequestException as e:
            last_exception = e
            if attempt < RETRY_MAX_ATTEMPTS - 1:
                logger.warning(f"Attempt {attempt + 1} failed, retrying in {delay}s: {e}")
                time.sleep(delay)
                delay *= 2
    
    logger.error(f"All {RETRY_MAX_ATTEMPTS} attempts failed: {last_exception}")
    return False

# ============================================================================
# TEXT RENDERING UTILITIES
# ============================================================================

def convert_markdown_to_discord(text: str) -> str:
    """Convert GitHub markdown to Discord markdown."""
    if not text:
        return ""
    
    # Convert headers to bold
    text = re.sub(r"^### (.*?)$", r"**\1**", text, flags=re.MULTILINE)
    text = re.sub(r"^## (.*?)$", r"**\1**", text, flags=re.MULTILINE)
    text = re.sub(r"^# (.*?)$", r"**\1**", text, flags=re.MULTILINE)
    
    # Clean up language specifiers in code blocks
    text = re.sub(r"```[a-z]*\n", "```\n", text)
    
    return text

def truncate_text(text: str, max_length: int = 500) -> str:
    """Safely truncate text with ellipsis."""
    if not text:
        return ""
    if len(text) <= max_length:
        return text
    return text[:max_length - 3] + "..."

# ============================================================================
# FILTER CHECKING
# ============================================================================

def check_filters(filters: Dict[str, Any], data: Dict[str, Any], event_type: str) -> bool:
    """Check if event data matches configured filters."""
    if not filters:
        return True
    
    for filter_key, filter_value in filters.items():
        if filter_key == "action":
            if data.get("action") != filter_value:
                return False
        
        elif filter_key == "is_draft":
            if event_type == "pull_request":
                is_draft = data.get("pull_request", {}).get("draft", False)
                if is_draft != filter_value:
                    return False
            elif event_type == "release":
                is_draft = data.get("release", {}).get("draft", False)
                if is_draft != filter_value:
                    return False
        
        elif filter_key == "labels_include":
            if event_type in ("issues", "pull_request"):
                obj = data.get("issue" if event_type == "issues" else "pull_request", {})
                labels = [l["name"] for l in obj.get("labels", [])]
                if not any(label in labels for label in filter_value):
                    return False
        
        elif filter_key == "labels_exclude":
            if event_type in ("issues", "pull_request"):
                obj = data.get("issue" if event_type == "issues" else "pull_request", {})
                labels = [l["name"] for l in obj.get("labels", [])]
                if any(label in labels for label in filter_value):
                    return False
        
        elif filter_key == "branch":
            if event_type == "push":
                ref = data.get("ref", "").replace("refs/heads/", "")
                branches = filter_value if isinstance(filter_value, list) else [filter_value]
                if ref not in branches:
                    return False
    
    return True

# ============================================================================
# DISCORD MESSAGE SENDING
# ============================================================================

def send_discord_message(webhook_url: str, embed: Optional[Dict[str, Any]] = None, 
                         content: Optional[str] = None, thread_name: Optional[str] = None) -> bool:
    """Send a message to Discord via webhook with retry logic."""
    if not webhook_url:
        logger.error("Webhook URL is empty")
        return False
    
    payload = {}
    if embed:
        payload["embeds"] = [embed]
    if content:
        payload["content"] = content
    if thread_name:
        payload["thread_name"] = thread_name
    
    def _post():
        response = requests.post(webhook_url, json=payload, timeout=10)
        response.raise_for_status()
        return True
    
    return retry_with_backoff(_post)

# ============================================================================
# FORMATTERS
# ============================================================================

def add_author_info(embed: Dict[str, Any], sender: Dict[str, Any]) -> None:
    """Add author avatar and name to embed."""
    if "author" not in embed and sender.get("login"):
        embed["author"] = {
            "name": sender.get("login"),
            "url": sender.get("html_url"),
            "icon_url": sender.get("avatar_url")
        }

def format_pull_request(data: Dict[str, Any], request_id: str = "") -> Dict[str, Any]:
    """Format pull request events."""
    pr = data.get("pull_request", {})
    repo = data.get("repository", {})
    sender = data.get("sender", {})
    action = data.get("action", "unknown")
    
    # Skip draft PRs unless configured otherwise
    if pr.get("draft") and not CONFIG.get("include_draft_prs"):
        return {}
    
    if not pr.get("title") or not repo.get("full_name"):
        logger.warning("PR event missing required fields")
        return {}
    
    action_emoji = {
        "opened": "🔄",
        "closed": "❌",
        "reopened": "↩️",
        "ready_for_review": "✅",
        "synchronize": "🔀",
        "review_requested": "👀"
    }.get(action, "🔄")
    
    labels = [l["name"] for l in pr.get("labels", [])]
    description = convert_markdown_to_discord(pr.get("body", ""))
    description = truncate_text(description, 500)
    
    embed = {
        "title": f"{action_emoji} PR {action.title()}: {pr.get('title')}",
        "url": pr.get("html_url"),
        "description": description or "No description provided",
        "color": COLOR_SCHEME["pull_request"],
        "fields": [
            {"name": "Repository", "value": repo.get("full_name"), "inline": True},
            {"name": "Branch", "value": f"`{pr.get('head', {}).get('ref')}` → `{pr.get('base', {}).get('ref')}`", "inline": True},
            {"name": "Changes", "value": f"+{pr.get('additions', 0)} -{pr.get('deletions', 0)}", "inline": True},
        ],
        "footer": {"text": f"PR #{pr.get('number')}"},
        "timestamp": pr.get("created_at")
    }
    
    if labels:
        embed["fields"].append({"name": "Labels", "value": ", ".join(labels), "inline": False})
    
    add_author_info(embed, sender)
    return {"embed": embed}

def format_push(data: Dict[str, Any], request_id: str = "") -> Dict[str, Any]:
    """Format push events."""
    commits = data.get("commits", [])
    repo = data.get("repository", {})
    sender = data.get("sender", {})
    ref = data.get("ref", "").replace("refs/heads/", "")
    
    if not commits:
        return {}
    
    commit_count = len(commits)
    latest = commits[0]
    message = latest.get("message", "").split("\n")[0]
    commit_url = latest.get("url", "")
    
    if commit_count == 1:
        content = f"🔨 **{sender.get('login')}** pushed to `{ref}` in `{repo.get('full_name')}`: [{message}]({commit_url})"
    else:
        content = f"🔨 **{sender.get('login')}** pushed {commit_count} commits to `{ref}` in `{repo.get('full_name')}` (latest: {message})"
    
    return {"content": content}

def format_issue(data: Dict[str, Any], request_id: str = "") -> Dict[str, Any]:
    """Format issue events."""
    issue = data.get("issue", {})
    repo = data.get("repository", {})
    sender = data.get("sender", {})
    action = data.get("action", "unknown")
    labels = [l["name"] for l in issue.get("labels", [])]
    
    # Skip pull request issues
    if "pull_request" in issue:
        return {}
    
    if not issue.get("title") or not repo.get("full_name"):
        logger.warning("Issue event missing required fields")
        return {}
    
    action_emoji = {
        "opened": "🚨",
        "closed": "✅",
        "reopened": "↩️",
        "labeled": "🏷️",
        "unlabeled": "🏷️"
    }.get(action, "🚨")
    
    description = convert_markdown_to_discord(issue.get("body", ""))
    description = truncate_text(description, 500)
    
    embed = {
        "title": f"{action_emoji} Issue {action.title()}: {issue.get('title')}",
        "url": issue.get("html_url"),
        "description": description or "No description provided",
        "color": COLOR_SCHEME["issues"],
        "fields": [
            {"name": "Repository", "value": repo.get("full_name"), "inline": True},
        ],
        "footer": {"text": f"Issue #{issue.get('number')}"}
    }
    
    if labels:
        embed["fields"].append({"name": "Labels", "value": ", ".join(labels), "inline": False})
    
    if issue.get("assignees"):
        assignees = [a["login"] for a in issue.get("assignees", [])]
        embed["fields"].append({"name": "Assigned to", "value": ", ".join(assignees), "inline": False})
    
    add_author_info(embed, sender)
    return {"embed": embed}

def format_release(data: Dict[str, Any], request_id: str = "") -> Dict[str, Any]:
    """Format release events."""
    release = data.get("release", {})
    repo = data.get("repository", {})
    sender = data.get("sender", {})
    
    # Skip draft releases unless configured otherwise
    if release.get("draft") and not CONFIG.get("include_draft_releases"):
        return {}
    
    if not release.get("tag_name") or not repo.get("full_name"):
        logger.warning("Release event missing required fields")
        return {}
    
    is_prerelease = release.get("prerelease", False)
    
    if is_prerelease:
        content = f"🎉 **Pre-Release Available!** [{release.get('tag_name')}]({release.get('html_url')}) is out now!"
        return {"content": content}
    
    description = convert_markdown_to_discord(release.get("body", ""))
    description = truncate_text(description, 1000)
    
    embed = {
        "title": f"🚀 New Release: {release.get('name') or release.get('tag_name')}",
        "url": release.get("html_url"),
        "description": description or "No release notes provided",
        "color": COLOR_SCHEME["release"],
        "fields": [
            {"name": "Tag", "value": release.get("tag_name"), "inline": True},
            {"name": "Repository", "value": repo.get("full_name"), "inline": True}
        ],
        "footer": {"text": "Release Notes"}
    }
    
    add_author_info(embed, sender)
    return {"embed": embed}

def format_discussion(data: Dict[str, Any], request_id: str = "") -> Dict[str, Any]:
    """Format discussion events."""
    discussion = data.get("discussion", {})
    repo = data.get("repository", {})
    sender = data.get("sender", {})
    action = data.get("action", "unknown")
    
    if not discussion.get("title") or not repo.get("full_name"):
        logger.warning("Discussion event missing required fields")
        return {}
    
    action_emoji = {
        "created": "💬",
        "answered": "✅",
        "labeled": "🏷️",
        "unlabeled": "🏷️"
    }.get(action, "💬")
    
    description = truncate_text(discussion.get("body", ""), 500)
    
    embed = {
        "title": f"{action_emoji} Discussion {action.title()}: {discussion.get('title')}",
        "url": discussion.get("html_url"),
        "description": description or "No description provided",
        "color": COLOR_SCHEME["discussion"],
        "fields": [
            {"name": "Repository", "value": repo.get("full_name"), "inline": True},
        ],
        "footer": {"text": f"Discussion #{discussion.get('number')}"}
    }
    
    add_author_info(embed, sender)
    return {"embed": embed}

def format_pull_request_review(data: Dict[str, Any], request_id: str = "") -> Dict[str, Any]:
    """Format pull request review events."""
    review = data.get("pull_request_review", {})
    pr = data.get("pull_request", {})
    repo = data.get("repository", {})
    sender = data.get("sender", {})
    action = data.get("action", "unknown")
    
    if not pr.get("title") or not repo.get("full_name"):
        logger.warning("PR Review event missing required fields")
        return {}
    
    state = review.get("state", "unknown")
    action_emoji = {
        "submitted": "👁️" if state == "approved" else "💭",
        "edited": "✏️",
        "dismissed": "🚫"
    }.get(action, "👁️")
    
    description = truncate_text(review.get("body", ""), 500)
    
    embed = {
        "title": f"{action_emoji} PR Review {state.title()}: {pr.get('title')}",
        "url": review.get("html_url"),
        "description": description or "No review comment",
        "color": COLOR_SCHEME["pull_request_review"],
        "fields": [
            {"name": "Repository", "value": repo.get("full_name"), "inline": True},
            {"name": "PR", "value": f"[#{pr.get('number')}]({pr.get('html_url')})", "inline": True},
        ],
        "footer": {"text": f"Review on PR #{pr.get('number')}"}
    }
    
    add_author_info(embed, sender)
    return {"embed": embed}

def format_workflow_run(data: Dict[str, Any], request_id: str = "") -> Dict[str, Any]:
    """Format workflow run events."""
    workflow_run = data.get("workflow_run", {})
    repo = data.get("repository", {})
    
    if not workflow_run.get("name") or not repo.get("full_name"):
        logger.warning("Workflow run event missing required fields")
        return {}
    
    conclusion = workflow_run.get("conclusion", "unknown")
    action_emoji = {
        "completed": "✅" if conclusion == "success" else "❌",
        "requested": "🔄"
    }.get(data.get("action", ""), "🔄")
    
    embed = {
        "title": f"{action_emoji} Workflow: {workflow_run.get('name')}",
        "url": workflow_run.get("html_url"),
        "description": f"Conclusion: {conclusion}",
        "color": COLOR_SCHEME["workflow_run"],
        "fields": [
            {"name": "Repository", "value": repo.get("full_name"), "inline": True},
            {"name": "Branch", "value": workflow_run.get("head_branch"), "inline": True},
        ],
        "footer": {"text": f"Workflow Run #{workflow_run.get('id')}"}
    }
    
    return {"embed": embed}

def format_repository(data: Dict[str, Any], request_id: str = "") -> Dict[str, Any]:
    """Format repository events."""
    repo = data.get("repository", {})
    sender = data.get("sender", {})
    action = data.get("action", "unknown")
    
    if not repo.get("full_name"):
        logger.warning("Repository event missing required fields")
        return {}
    
    action_emoji = {
        "created": "🆕",
        "deleted": "🗑️",
        "publicized": "🌐",
        "privatized": "🔒"
    }.get(action, "📦")
    
    embed = {
        "title": f"{action_emoji} Repository {action.title()}: {repo.get('full_name')}",
        "url": repo.get("html_url"),
        "description": repo.get("description") or "No description",
        "color": COLOR_SCHEME["repository"],
        "fields": [
            {"name": "Stars", "value": str(repo.get("stargazers_count", 0)), "inline": True},
            {"name": "Forks", "value": str(repo.get("forks_count", 0)), "inline": True},
            {"name": "Language", "value": repo.get("language") or "N/A", "inline": True},
        ]
    }
    
    add_author_info(embed, sender)
    return {"embed": embed}

# ============================================================================
# EVENT ROUTING & PROCESSING
# ============================================================================

def get_webhook_for_event(event_type: str, data: Dict[str, Any]) -> Optional[str]:
    """Determine which webhook to use based on event type and context."""
    # Check config-based routing first
    event_config = get_config_for_event(event_type)
    if event_config and "webhook" in event_config:
        webhook_env = event_config["webhook"]
        return os.environ.get(webhook_env)
    
    # Fallback to default routing
    if event_type in ("pull_request", "issues", "discussion", "pull_request_review"):
        return os.environ.get(WEBHOOK_CONFIG["dev"])
    
    if event_type == "push":
        ref = data.get("ref", "").replace("refs/heads/", "")
        if ref == "main":
            return os.environ.get(WEBHOOK_CONFIG["alerts"])
        return os.environ.get(WEBHOOK_CONFIG["dev"])
    
    if event_type == "release":
        is_prerelease = data.get("release", {}).get("prerelease", False)
        if is_prerelease:
            return os.environ.get(WEBHOOK_CONFIG["dev"])
        return os.environ.get(WEBHOOK_CONFIG["announcements"])
    
    if event_type in ("workflow_run", "repository"):
        return os.environ.get(WEBHOOK_CONFIG["dev"])
    
    return None

def get_formatter_for_event(event_type: str) -> Optional[Callable]:
    """Get the appropriate formatter for the event type."""
    formatters = {
        "pull_request": format_pull_request,
        "push": format_push,
        "issues": format_issue,
        "release": format_release,
        "discussion": format_discussion,
        "pull_request_review": format_pull_request_review,
        "workflow_run": format_workflow_run,
        "repository": format_repository
    }
    return formatters.get(event_type)

def process_event(event_type: str, data: Dict[str, Any], request_id: str = "") -> int:
    """Process a GitHub webhook event and send to Discord if applicable."""
    metrics["total_events"] += 1
    metrics["events_by_type"][event_type] += 1
    
    if event_type == "ping":
        log_with_request_id("info", "Received ping event", request_id)
        return 0
    
    # Get appropriate formatter
    formatter = get_formatter_for_event(event_type)
    if not formatter:
        log_with_request_id("info", f"No handler for event type: {event_type}", request_id)
        return 0
    
    # Check filters if configured
    event_config = get_config_for_event(event_type)
    if event_config and "filters" in event_config:
        if not check_filters(event_config["filters"], data, event_type):
            metrics["filtered_events"] += 1
            log_with_request_id("info", f"Event filtered out: {event_type}", request_id)
            return 0
    
    # Get message data
    message_data = formatter(data, request_id)
    if not message_data:
        log_with_request_id("info", f"No message generated for event: {event_type}", request_id)
        return 0
    
    # Get webhook URL
    webhook_url = get_webhook_for_event(event_type, data)
    if not webhook_url:
        log_with_request_id("warning", f"No webhook configured for event type: {event_type}", request_id)
        return 0
    
    # Send message
    action = data.get("action", "")
    log_with_request_id("info", f"Processing {event_type} event (action: {action})", request_id)
    
    thread_name = None
    if CONFIG.get("enable_threads") and message_data.get("embed"):
        pr_number = data.get("pull_request", {}).get("number")
        if pr_number:
            thread_name = f"PR #{pr_number} Discussion"
    
    success = send_discord_message(
        webhook_url,
        embed=message_data.get("embed"),
        content=message_data.get("content"),
        thread_name=thread_name
    )
    
    if success:
        metrics["successful_sends"] += 1
    else:
        metrics["failed_sends"] += 1
    
    return 1 if success else 0

# ============================================================================
# FLASK ENDPOINTS
# ============================================================================

@app.route("/webhook", methods=["POST"])
def webhook():
    """Handle GitHub webhook POST requests."""
    request_id = str(uuid.uuid4())[:8]
    
    # Check rate limiting
    client_ip = request.remote_addr
    if is_rate_limited(client_ip):
        log_with_request_id("warning", f"Rate limit exceeded for IP: {client_ip}", request_id)
        return jsonify({"error": "Rate limit exceeded"}), 429
    
    # Verify webhook signature
    if GITHUB_SECRET:
        signature = request.headers.get("X-Hub-Signature-256", "")
        if not signature or not verify_webhook_signature(request.data, signature):
            metrics["signature_failures"] += 1
            log_with_request_id("warning", f"Invalid webhook signature from {client_ip}", request_id)
            return jsonify({"error": "Invalid signature"}), 401
    
    event_type = request.headers.get("X-GitHub-Event")
    if not event_type:
        log_with_request_id("warning", "Webhook received without X-GitHub-Event header", request_id)
        return jsonify({"error": "Missing X-GitHub-Event header"}), 400
    
    data = request.json
    if not data:
        log_with_request_id("warning", f"Webhook received for {event_type} with no data", request_id)
        return jsonify({"error": "No data received"}), 400
    
    if event_type == "ping":
        log_with_request_id("info", "Ping event received and acknowledged", request_id)
        return jsonify({"message": "Pong!"}), 200

    triggered_actions = process_event(event_type, data, request_id)
    return jsonify({"message": f"Processed event. Triggered {triggered_actions} actions.", "request_id": request_id}), 200

@app.route("/health", methods=["GET"])
def health():
    """Health check endpoint."""
    uptime = time.time() - metrics["start_time"]
    return jsonify({"status": "healthy", "uptime_seconds": uptime}), 200

@app.route("/metrics", methods=["GET"])
def get_metrics():
    """Return metrics about webhook processing."""
    uptime = time.time() - metrics["start_time"]
    success_rate = (metrics["successful_sends"] / max(metrics["total_events"], 1)) * 100 if metrics["total_events"] > 0 else 0
    
    return jsonify({
        "uptime_seconds": uptime,
        "total_events": metrics["total_events"],
        "successful_sends": metrics["successful_sends"],
        "failed_sends": metrics["failed_sends"],
        "filtered_events": metrics["filtered_events"],
        "signature_failures": metrics["signature_failures"],
        "success_rate_percent": round(success_rate, 2),
        "events_by_type": dict(metrics["events_by_type"])
    }), 200

@app.errorhandler(404)
def not_found(error):
    """Handle 404 errors."""
    return jsonify({
        "error": "Not found",
        "endpoints": {
            "POST /webhook": "GitHub webhook handler",
            "GET /health": "Health check",
            "GET /metrics": "Metrics dashboard"
        }
    }), 404

@app.errorhandler(500)
def internal_error(error):
    """Handle 500 errors."""
    logger.error(f"Internal server error: {error}")
    return jsonify({"error": "Internal server error"}), 500

# ============================================================================
# STARTUP & INITIALIZATION
# ============================================================================

def validate_startup():
    """Validate configuration on startup."""
    webhooks_configured = any([
        os.environ.get(WEBHOOK_CONFIG["dev"]),
        os.environ.get(WEBHOOK_CONFIG["alerts"]),
        os.environ.get(WEBHOOK_CONFIG["announcements"])
    ])
    
    if not webhooks_configured:
        logger.warning("⚠️  WARNING: No Discord webhooks configured!")
        logger.warning("Set at least one of: DISCORD_WEBHOOK_DEV, DISCORD_WEBHOOK_ALERTS, DISCORD_WEBHOOK_ANNOUNCEMENTS")
        logger.warning("Events will be processed but not sent to Discord.")
    else:
        logger.info("✓ Discord webhooks configured successfully")
    
    if GITHUB_SECRET:
        logger.info("✓ Webhook signature verification enabled")
    else:
        logger.warning("⚠️  GITHUB_WEBHOOK_SECRET not set - signature verification disabled")

if __name__ == "__main__":
    load_config()
    
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # Run in "one-shot" mode for GitHub Actions
        logger.info("Running in GitHub Action mode")
        
        event_path = os.environ.get("GITHUB_EVENT_PATH")
        event_name = os.environ.get("GITHUB_EVENT_NAME")
        
        if not event_path or not event_name:
            logger.error("Missing GITHUB_EVENT_PATH or GITHUB_EVENT_NAME")
            exit(1)
        
        try:
            with open(event_path, "r") as f:
                event_data = json.load(f)
        except FileNotFoundError:
            logger.error(f"Event file not found: {event_path}")
            exit(1)
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse event JSON: {e}")
            exit(1)
        except Exception as e:
            logger.error(f"Failed to load event data: {e}")
            exit(1)
        
        count = process_event(event_name, event_data)
        logger.info(f"Processed event '{event_name}'. Triggered {count} actions.")
    else:
        # Run in server mode
        validate_startup()
        logger.info("Starting GitHub-Discord Bridge server on http://0.0.0.0:5000")
        logger.info("Endpoints:")
        logger.info("  POST /webhook - GitHub webhook handler")
        logger.info("  GET  /health  - Health check")
        logger.info("  GET  /metrics - Metrics dashboard")
        app.run(host="0.0.0.0", port=5000)

