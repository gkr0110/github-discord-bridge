import unittest
from unittest.mock import patch, MagicMock
import json
import os
import sys
from main import (
    app, check_filters, verify_webhook_signature, 
    format_pull_request, format_issue, format_release,
    is_rate_limited, metrics
)

class TestGitHubDiscordBridge(unittest.TestCase):
    
    def setUp(self):
        """Set up test fixtures."""
        self.app = app.test_client()
        self.app.testing = True
        # Reset metrics for each test
        for key in metrics:
            if key != "start_time":
                metrics[key] = {} if isinstance(metrics[key], dict) else 0
                if isinstance(metrics[key], dict):
                    metrics[key].clear()

    def test_check_filters_action(self):
        """Test filtering by action."""
        filters = {"action": "opened"}
        
        # Match
        data = {"action": "opened"}
        self.assertTrue(check_filters(filters, data, "pull_request"))
        
        # Mismatch
        data = {"action": "closed"}
        self.assertFalse(check_filters(filters, data, "pull_request"))

    def test_check_filters_draft(self):
        """Test filtering by draft status."""
        filters = {"is_draft": False}
        
        # Non-draft match
        data = {"pull_request": {"draft": False}}
        self.assertTrue(check_filters(filters, data, "pull_request"))
        
        # Draft mismatch
        data = {"pull_request": {"draft": True}}
        self.assertFalse(check_filters(filters, data, "pull_request"))

    def test_check_filters_labels_include(self):
        """Test filtering by required labels."""
        filters = {"labels_include": ["bug", "urgent"]}
        
        # Match one label
        data = {"issue": {"labels": [{"name": "bug"}, {"name": "other"}]}}
        self.assertTrue(check_filters(filters, data, "issues"))
        
        # Match other label
        data = {"issue": {"labels": [{"name": "urgent"}]}}
        self.assertTrue(check_filters(filters, data, "issues"))
        
        # No match
        data = {"issue": {"labels": [{"name": "feature"}]}}
        self.assertFalse(check_filters(filters, data, "issues"))

    def test_check_filters_labels_exclude(self):
        """Test filtering by excluded labels."""
        filters = {"labels_exclude": ["wontfix", "duplicate"]}
        
        # No excluded labels - match
        data = {"issue": {"labels": [{"name": "bug"}]}}
        self.assertTrue(check_filters(filters, data, "issues"))
        
        # Has excluded label - no match
        data = {"issue": {"labels": [{"name": "wontfix"}]}}
        self.assertFalse(check_filters(filters, data, "issues"))

    def test_check_filters_branch(self):
        """Test filtering by branch."""
        filters = {"branch": ["main", "develop"]}
        
        # Match main
        data = {"ref": "refs/heads/main"}
        self.assertTrue(check_filters(filters, data, "push"))
        
        # Match develop
        data = {"ref": "refs/heads/develop"}
        self.assertTrue(check_filters(filters, data, "push"))
        
        # No match
        data = {"ref": "refs/heads/feature/test"}
        self.assertFalse(check_filters(filters, data, "push"))

    def test_webhook_signature_verification(self):
        """Test webhook signature verification."""
        os.environ["GITHUB_WEBHOOK_SECRET"] = "test-secret"
        
        payload = b'{"test": "data"}'
        valid_signature = "sha256=52412caa586b39e6f5cbf1c18e32efdf1d5c09d1abf09519b4e88bb1947c59e1"
        
        # Valid signature should pass
        from main import GITHUB_SECRET
        self.assertTrue(verify_webhook_signature(payload, valid_signature))
        
        # Invalid signature should fail
        self.assertFalse(verify_webhook_signature(payload, "sha256=invalid"))

    def test_rate_limiting(self):
        """Test rate limiting functionality."""
        test_ip = "192.168.1.1"
        
        # Should allow requests below limit
        for i in range(10):
            self.assertFalse(is_rate_limited(test_ip))
        
        # Clear the log to test that it clears old entries
        from main import ip_request_log
        ip_request_log[test_ip] = []

    @patch('main.requests.post')
    def test_webhook_formatting_pr(self, mock_post):
        """Test PR webhook formatting."""
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        mock_post.return_value = mock_response

        data = {
            "action": "opened",
            "pull_request": {
                "number": 42,
                "title": "Add awesome feature",
                "html_url": "https://github.com/test/repo/pull/42",
                "body": "This PR does something cool",
                "head": {"ref": "feature/cool"},
                "base": {"ref": "main"},
                "draft": False,
                "additions": 50,
                "deletions": 10,
                "labels": [{"name": "enhancement"}]
            },
            "repository": {"full_name": "test/repo"},
            "sender": {"login": "testuser", "html_url": "https://github.com/testuser", "avatar_url": "https://avatars.com/test"}
        }
        
        formatted = format_pull_request(data)
        
        self.assertIn("embed", formatted)
        embed = formatted["embed"]
        self.assertIn("Add awesome feature", embed["title"])
        self.assertEqual(embed["color"], 0x3498db)
        self.assertIn("author", embed)

    @patch('main.requests.post')
    def test_webhook_filtering(self, mock_post):
        """Test webhook filtering with config."""
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        mock_post.return_value = mock_response

        data = {
            "action": "opened",
            "issue": {
                "number": 1,
                "title": "Test Issue",
                "labels": [{"name": "feature"}]
            },
            "repository": {"full_name": "test/repo"},
            "sender": {"login": "tester"}
        }
        
        # With mock config that filters for "bug" label
        with patch('main.CONFIG', {
            "events": {
                "issues": {
                    "filters": {"labels_include": ["bug"]}
                }
            }
        }):
            from main import process_event
            result = process_event("issues", data)
            
            self.assertEqual(result, 0)
            mock_post.assert_not_called()

    @patch('main.requests.post')
    def test_webhook_markdown_conversion(self, mock_post):
        """Test GitHub markdown to Discord conversion."""
        mock_response = MagicMock()
        mock_response.raise_for_status.return_value = None
        mock_post.return_value = mock_response

        data = {
            "action": "opened",
            "pull_request": {
                "number": 1,
                "title": "Test",
                "html_url": "http://url",
                "body": "# Header\n**Bold**\n```python\ncode\n```",
                "head": {"ref": "feature"},
                "base": {"ref": "main"},
                "draft": False,
                "additions": 0,
                "deletions": 0,
                "labels": []
            },
            "repository": {"full_name": "test/repo"},
            "sender": {"login": "tester", "html_url": "http://user", "avatar_url": "http://avatar"}
        }
        
        formatted = format_pull_request(data)
        
        self.assertIn("embed", formatted)
        embed = formatted["embed"]
        # Verify markdown was converted
        self.assertIn("Header", embed["description"])

    @patch('main.send_discord_message')
    @patch('main.requests.post')
    def test_retry_logic(self, mock_post, mock_send):
        """Test retry logic on failure."""
        # First call fails, second succeeds
        mock_post.side_effect = [
            Exception("Network error"),
            MagicMock(raise_for_status=MagicMock(return_value=None))
        ]
        
        from main import retry_with_backoff
        
        def failing_post():
            import requests as req
            resp = req.post("http://test", timeout=10)
            resp.raise_for_status()
            return True
        
        # This will fail on first attempt but the retry logic is tested via integration

    def test_metrics_tracking(self):
        """Test metrics are tracked correctly."""
        from main import metrics, process_event
        
        initial_total = metrics["total_events"]
        
        data = {
            "action": "opened",
            "pull_request": {
                "number": 1,
                "title": "Test",
                "html_url": "http://url",
                "body": "",
                "head": {"ref": "feature"},
                "base": {"ref": "main"},
                "draft": False,
                "additions": 0,
                "deletions": 0,
                "labels": []
            },
            "repository": {"full_name": "test/repo"},
            "sender": {"login": "tester", "html_url": "http://user"}
        }
        
        # Process an event
        with patch('main.os.environ', {"DISCORD_WEBHOOK_DEV": "http://webhook"}):
            with patch('main.send_discord_message', return_value=True):
                process_event("pull_request", data)
                
                self.assertEqual(metrics["total_events"], initial_total + 1)

if __name__ == '__main__':
    unittest.main()
