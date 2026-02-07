# GitHub-Discord Bridge

![Docker Build and Push](https://github.com/gkr0110/github-discord-bridge/actions/workflows/docker-publish.yml/badge.svg)

A powerful, production-ready bridge that forwards GitHub webhook events to Discord channels with rich formatting, security features, and advanced configuration options.

## ✨ Features

### Core Features
- **Zero-Config Default**: Works out of the box with sensible defaults!
- **Security**: Webhook signature verification (HMAC-SHA256)
- **Reliability**: Automatic retry logic with exponential backoff
- **Rate Limiting**: Built-in protection against abuse (100 requests per 5 minutes)
- **Metrics & Monitoring**: Track events and success rates via `/metrics` endpoint

### Event Support
- **Pull Requests**: Rich formatting with author, branch info, and stats
- **Commits**: Smart routing based on branch (main → alerts, others → dev)
- **Issues**: Full details with labels and assignees
- **Releases**: Separate handling for main releases vs pre-releases
- **Discussions** (New!): Full discussion thread tracking
- **Pull Request Reviews** (New!): Track code reviews with approval status
- **Workflow Runs** (New!): CI/CD pipeline notifications
- **Repository Events** (New!): Repository creation, deletion, etc.

### Advanced Features
- **Configuration File** (`discord-bridge.yml`): Advanced event filtering and routing
- **Event Filtering**: Filter by action, labels, branches, draft status
- **Threading Support**: Organize PR discussions in Discord threads
- **Author Avatars**: Display GitHub avatars in embeds
- **Markdown Conversion**: Convert GitHub markdown to Discord format
- **Structured Logging**: Request IDs for traceability
- **Automatic Startup Validation**: Warns about missing configuration

## How It Works

The bridge automatically routes events to Discord webhooks based on type and context:

| Event | Default Condition | Webhook |
|-------|-------------------|---------|
| Pull Request | Any action (non-draft) | `DISCORD_WEBHOOK_DEV` |
| Push | Main branch | `DISCORD_WEBHOOK_ALERTS` |
| Push | Other branches | `DISCORD_WEBHOOK_DEV` |
| Issue | Any action | `DISCORD_WEBHOOK_DEV` |
| Release | Pre-release | `DISCORD_WEBHOOK_DEV` |
| Release | Main release | `DISCORD_WEBHOOK_ANNOUNCEMENTS` |
| Discussion | Created | `DISCORD_WEBHOOK_DEV` |
| PR Review | Submitted | `DISCORD_WEBHOOK_DEV` |
| Workflow | Completed | `DISCORD_WEBHOOK_DEV` |
| Repository | Created | `DISCORD_WEBHOOK_DEV` |

## Prerequisites

- A GitHub Repository
- A Discord Server with webhook permissions
- (Optional) PyYAML for advanced configuration

## Installation & Setup

### Quick Start

```bash
# Clone and install
git clone https://github.com/gkr0110/github-discord-bridge.git
cd github-discord-bridge
pip install -r requirements.txt
```

### Environment Variables

All webhook URLs are passed via environment variables:

```bash
# Required for Discord notifications
DISCORD_WEBHOOK_DEV          # Default: PRs, issues, discussions
DISCORD_WEBHOOK_ALERTS       # Default: main branch pushes
DISCORD_WEBHOOK_ANNOUNCEMENTS # Default: main releases

# Optional: Enable webhook signature verification
GITHUB_WEBHOOK_SECRET="your-webhook-secret"
```

## Deployment

### Option 1: GitHub Action (Recommended)

Easiest setup - runs within your workflow:

```yaml
name: Discord Notifications

on:
  push:
  pull_request:
  issues:
  discussion:
  pull_request_review:
  release:
    types: [published, created]

jobs:
  notify:
    runs-on: ubuntu-latest
    steps:
      - uses: gkr0110/github-discord-bridge@main
        with:
          webhook_dev: ${{ secrets.DISCORD_WEBHOOK_DEV }}
          webhook_alerts: ${{ secrets.DISCORD_WEBHOOK_ALERTS }}
          webhook_announcements: ${{ secrets.DISCORD_WEBHOOK_ANNOUNCEMENTS }}
          # Optional: webhook secret for signature verification
          webhook_secret: ${{ secrets.GITHUB_WEBHOOK_SECRET }}
```

### Option 2: Standalone Server

Great for multiple repositories:

#### Local Development

```bash
# Install dependencies
pip install -r requirements.txt

# Set environment variables
export DISCORD_WEBHOOK_DEV="https://discord.com/api/webhooks/..."
export DISCORD_WEBHOOK_ALERTS="https://discord.com/api/webhooks/..."

# Run server
python main.py
# Server starts on http://0.0.0.0:5000
```

#### Docker

```bash
# Build image
docker build -t github-discord-bridge .

# Run container
docker run -d \
  -p 5000:5000 \
  -e DISCORD_WEBHOOK_DEV="url" \
  -e DISCORD_WEBHOOK_ALERTS="url" \
  -e GITHUB_WEBHOOK_SECRET="secret" \
  github-discord-bridge
```

#### Configure GitHub Webhooks

For each repository:

1. Go to **Settings** → **Webhooks** → **Add webhook**
2. **Payload URL**: `https://your-server.com:5000/webhook`
3. **Content type**: `application/json`
4. **Secret**: (Optional but recommended) Set to `GITHUB_WEBHOOK_SECRET`
5. **Events**: Select events to monitor
6. **Active**: ✓ Enabled

## Advanced Configuration

Create a `discord-bridge.yml` file for advanced event filtering and routing:

```yaml
# Example configuration
include_draft_prs: false
include_draft_releases: false
enable_threads: true  # Create Discord threads for PR discussions

events:
  pull_request:
    webhook: DISCORD_WEBHOOK_DEV
    filters:
      labels_include: ["bug", "critical"]
      labels_exclude: ["wontfix"]
      is_draft: false
  
  push:
    webhook: DISCORD_WEBHOOK_ALERTS
    filters:
      branch: [main, develop, staging]
  
  issues:
    webhook: DISCORD_WEBHOOK_DEV
    filters:
      action: opened
      labels_include: ["bug"]
  
  release:
    webhook: DISCORD_WEBHOOK_ANNOUNCEMENTS
    filters:
      is_draft: false
```

See [discord-bridge.example.yml](discord-bridge.example.yml) for complete examples.

### Filter Options

| Filter | Values | Example |
|--------|--------|---------|
| `action` | string | `opened`, `closed`, `synchronize` |
| `is_draft` | boolean | `true` or `false` |
| `labels_include` | array | `["bug", "critical"]` |
| `labels_exclude` | array | `["wontfix"]` |
| `branch` | string or array | `main` or `["main", "develop"]` |

## Monitoring

### Health Check Endpoint

```bash
curl http://localhost:5000/health
# Returns: {"status": "healthy", "uptime_seconds": 3600}
```

### Metrics Dashboard

```bash
curl http://localhost:5000/metrics
# Returns:
# {
#   "uptime_seconds": 3600,
#   "total_events": 150,
#   "successful_sends": 148,
#   "failed_sends": 2,
#   "filtered_events": 3,
#   "signature_failures": 0,
#   "success_rate_percent": 98.67,
#   "events_by_type": {"pull_request": 45, "issues": 30, ...}
# }
```

## Security Features

### Webhook Signature Verification

Set `GITHUB_WEBHOOK_SECRET` to verify webhook authenticity:

```bash
export GITHUB_WEBHOOK_SECRET="your-secret-from-github"
```

The bridge validates HMAC-SHA256 signatures from GitHub automatically.

### Rate Limiting

- **100 requests** per **5 minutes** per IP
- Returns `HTTP 429` when exceeded
- Configurable in main.py

### Startup Validation

The server warns about missing webhooks on startup:

```
⚠️  WARNING: No Discord webhooks configured!
Set at least one of: DISCORD_WEBHOOK_DEV, DISCORD_WEBHOOK_ALERTS, DISCORD_WEBHOOK_ANNOUNCEMENTS
```

## Message Format Examples

### Pull Request
```
🔄 PR Opened: Add user authentication
Repository: myorg/myrepo
Branch: `feature/auth` → `main`
Changes: +125 -30
Labels: enhancement
Author: johndoe [avatar]
```

### Issue with Labels
```
🚨 Issue Opened: Memory leak in cache system
Repository: myorg/myrepo
Labels: bug, critical
Assigned to: janedoe
Author: johndoe [avatar]
```

### Release Notification
```
🚀 New Release: v1.2.0
Tag: v1.2.0
Repository: myorg/myrepo
Author: johndoe [avatar]
```

### Workflow Status
```
✅ Workflow: Tests
Conclusion: success
Repository: myorg/myrepo
Branch: main
```

## API Endpoints

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/webhook` | POST | GitHub webhook receiver |
| `/health` | GET | Health check |
| `/metrics` | GET | Metrics dashboard |

## Error Handling

### Automatic Retries

Failed Discord API calls are automatically retried with exponential backoff:
- Attempt 1: Immediate
- Attempt 2: After 1 second
- Attempt 3: After 2 seconds

### Logging

All operations are logged with request IDs for traceability:

```
[abc12345] Processing pull_request event (action: opened)
[abc12345] Processed event. Triggered 1 actions.
```

## Testing

Run the test suite:

```bash
python -m pytest test_payloads.py -v
```

Or with unittest:

```bash
python -m unittest test_payloads.py
```

## Troubleshooting

**Events not showing in Discord?**
- Verify webhook URLs are valid (should start with `https://discord.com/api/webhooks/`)
- Check if webhook channel still exists
- Review logs for error messages
- Test webhook with: `curl -X POST <webhook-url> -d '{"content":"test"}'`

**Rate limited / 429 errors?**
- Wait 5 minutes for the rate limit window to reset
- Check if multiple servers are using the same IP address

**Signature verification failures?**
- Ensure `GITHUB_WEBHOOK_SECRET` matches GitHub's webhook secret
- Check that request body is raw/unmodified

**Missing event types?**
- Ensure GitHub webhook is configured to send those events
- Check if event formatter exists (see `get_formatter_for_event` in code)

## Contributing

Contributions welcome! Areas for improvement:
- Additional event type support
- Custom formatters via plugins
- Multi-server routing
- Rate limiting per channel/webhook

## License

MIT
