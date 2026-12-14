"""9router combo sync client (stdlib only).

Logs into a local 9router dashboard (default http://localhost:20128) and
updates (or creates) a combo with the current free text models from vilao.ai.
"""

from __future__ import annotations

import http.cookiejar
import json
import urllib.error
import urllib.request

DEFAULT_ROUTER_URL = "http://localhost:20128"
DEFAULT_COMBO_NAME = "vilaoai-free"
DEFAULT_NODE_PREFIX = "vilaoai"


class NineRouterError(RuntimeError):
    pass


class NineRouterClient:
    def __init__(self, base_url: str = DEFAULT_ROUTER_URL, timeout: int = 15) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._cj = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._cj))

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise NineRouterError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise NineRouterError(f"cannot reach {self.base_url}: {exc.reason}") from exc

    def login(self, password: str) -> dict:
        return self._request("POST", "/api/auth/login", {"password": password})

    def detect_vilao_prefix(self, fallback: str = DEFAULT_NODE_PREFIX) -> str:
        """Find the OpenAI-compatible node prefix pointing at api.vilao.ai."""
        data = self._request("GET", "/api/provider-nodes")
        for node in data.get("nodes") or []:
            base = (node.get("baseUrl") or "").lower()
            if "vilao.ai" in base and node.get("prefix"):
                return str(node["prefix"])
        return fallback

    def list_combos(self) -> list[dict]:
        return list(self._request("GET", "/api/combos").get("combos") or [])

    def upsert_combo(self, name: str, models: list[str]) -> tuple[str, dict]:
        """Update existing combo by name, or create it if missing."""
        existing = next((c for c in self.list_combos() if c.get("name") == name), None)
        if existing:
            updated = self._request(
                "PUT",
                f"/api/combos/{existing['id']}",
                {"name": name, "models": models},
            )
            return "updated", updated
        created = self._request("POST", "/api/combos", {"name": name, "models": models})
        return "created", created


def build_free_combo_models(
    models: list[dict],
    node_prefix: str = DEFAULT_NODE_PREFIX,
    min_success_rate: float = 0.0,
) -> list[str]:
    """Select free text models sorted by success_rate descending."""
    candidates = [
        m
        for m in models
        if m.get("is_free")
        and (m.get("type") in (None, "text"))
        and ((m.get("success_rate") or 0.0) >= min_success_rate if min_success_rate > 0 else True)
    ]
    candidates.sort(key=lambda m: (m.get("success_rate") is None, -(m.get("success_rate") or 0.0)))
    return [f"{node_prefix}/{m['call_name']}" for m in candidates]


def sync_free_combo(
    models: list[dict],
    password: str,
    base_url: str = DEFAULT_ROUTER_URL,
    combo_name: str = DEFAULT_COMBO_NAME,
    node_prefix: str | None = None,
    min_success_rate: float = 0.0,
) -> dict:
    """Authenticate to 9router and sync the free-model combo."""
    client = NineRouterClient(base_url=base_url)
    client.login(password)
    prefix = node_prefix or client.detect_vilao_prefix()
    combo_models = build_free_combo_models(models, node_prefix=prefix, min_success_rate=min_success_rate)
    if not combo_models:
        raise NineRouterError("no free text models matched to sync")
    action, combo = client.upsert_combo(combo_name, combo_models)
    return {
        "action": action,
        "combo": combo,
        "node_prefix": prefix,
        "count": len(combo_models),
    }
