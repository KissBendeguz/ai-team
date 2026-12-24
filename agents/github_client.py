"""GitHub REST client. Only the runner can issue HTTP calls; the model cannot."""
import time
import re
import requests
import jwt


class GitHubError(RuntimeError):
    pass


class GitHub:
    BASE = "https://api.github.com"

    def __init__(self, repository, client_id, private_key):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("Invalid GITHUB_REPOSITORY (expected owner/repo)")
        self.repository = repository
        self.prefix = "/repos/" + repository
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "sam-ai-team/1.0"})
        now = int(time.time())
        signed = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": client_id}, private_key, algorithm="RS256")
        self.session.headers["Authorization"] = "Bearer " + signed
        try:
            app = self._request("GET", "/app")
            self.bot_login = app["slug"] + "[bot]"
            installation = self._request("GET", self.prefix + "/installation")
            token = self._request("POST", f"/app/installations/{int(installation['id'])}/access_tokens", json={"repositories": [repository.split('/')[1]], "permissions": {"contents": "read", "issues": "write", "pull_requests": "write"}})
            self.session.headers["Authorization"] = "Bearer " + token["token"]
        except Exception:
            self.session.close()
            raise
        print(f"GitHub App authenticated: {self.bot_login}")

    def _request(self, method, path, **kwargs):
        # Never pass URLs from model output or follow redirects with credentials.
        try:
            r = self.session.request(method, self.BASE + path, timeout=(5, 15), allow_redirects=False, **kwargs)
        except requests.RequestException:
            raise GitHubError(f"GitHub {method} {path}: network error; not retried") from None
        if not 200 <= r.status_code < 300:
            try:
                message = r.json().get("message", "")
            except ValueError:
                message = ""
            # GitHub's short API error, not headers or request payload.
            raise GitHubError(f"GitHub {method} {path}: HTTP {r.status_code} {str(message)[:250]}")
        return r.json() if r.content else None

    def get(self, suffix, **params):
        return self._request("GET", self.prefix + suffix, params=params)

    def create_issue(self, title, body):
        return self._request("POST", self.prefix + "/issues", json={"title": title, "body": body})

    def comment(self, number, body):
        return self._request("POST", self.prefix + f"/issues/{int(number)}/comments", json={"body": body})

    def review(self, number, commit_id, body):
        # The model can never select APPROVE or REQUEST_CHANGES.
        if type(number) is not int or number <= 0 or not re.fullmatch(r"[0-9a-f]{40}", commit_id):
            raise ValueError("Invalid PR review target or commit SHA")
        return self._request("POST", self.prefix + f"/pulls/{number}/reviews",
                             json={"commit_id": commit_id, "event": "COMMENT", "body": body})

    def close(self):
        # Revoke the installation token; failure here does not undo a successful write.
        try:
            self._request("DELETE", "/installation/token")
        except GitHubError:
            print("Token revocation failed; installation token will expire automatically.")
        finally:
            self.session.close()
