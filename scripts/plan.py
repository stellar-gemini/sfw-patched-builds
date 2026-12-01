"""Select the newest stable or preview release with an x64 desktop installer."""

import json
import os
import re
import random
import sys
import time
from http.client import IncompleteRead, RemoteDisconnected
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from tailscale_patch import build_fingerprint, dependency_version, select_variant

UPSTREAM = "SagerNet/sing-box"
TAG = re.compile(r"v([0-9]+)\.([0-9]+)\.([0-9]+)(?:-(alpha|beta|rc)\.([0-9]+))?")


def version_key(tag):
    match = TAG.fullmatch(tag)
    if not match:
        raise ValueError(f"Unsupported release tag: {tag}")
    major, minor, patch, stage, number = match.groups()
    return (int(major), int(minor), int(patch),
            {"alpha": 0, "beta": 1, "rc": 2, None: 3}[stage], int(number or 0))


def select_release(releases, channel, requested=""):
    if channel not in ("stable", "preview", "manual"):
        raise ValueError(f"Unsupported release channel: {channel}")
    if requested and not TAG.fullmatch(requested):
        raise ValueError("Expected a tag such as v1.14.5 or v1.15.0-alpha.14")
    if channel == "manual" and not requested:
        raise ValueError("The manual channel requires an explicit tag")
    qualifying = []
    for release in releases:
        tag = release["tag_name"]
        if not TAG.fullmatch(tag) or release["draft"]:
            continue
        if requested:
            if tag != requested:
                continue
        elif channel == "stable":
            if release["prerelease"] or "-" in tag:
                continue
        elif not release["prerelease"] or "-" not in tag:
            continue
        if any(asset["name"] == f"SFW-{tag[1:]}-x64.exe" for asset in release["assets"]):
            qualifying.append(release)
    if not qualifying:
        if requested:
            raise RuntimeError("No matching release with an official SFW x64 installer")
        return None
    return max(qualifying, key=lambda release: version_key(release["tag_name"]))


def read_url(request):
    """Retry complete GET reads; never return a partially received response."""
    for attempt in range(4):
        try:
            with urlopen(request, timeout=20) as response:
                return response.read()
        except HTTPError as error:
            if error.code not in (408, 429, 500, 502, 503, 504) or attempt == 3:
                raise
            retry_after = error.headers.get("Retry-After", "") if error.headers else ""
            delay = min(30, int(retry_after)) if retry_after.isdecimal() else 2 ** (attempt + 1)
            reason = f"HTTP {error.code}"
            error.close()
        except (URLError, TimeoutError, ConnectionError, IncompleteRead, RemoteDisconnected) as error:
            if attempt == 3:
                raise
            delay = 2 ** (attempt + 1)
            reason = type(error).__name__
        delay += random.uniform(0, 0.5)
        print(f"GET {request.full_url}: {reason}; retry {attempt + 1}/3 in {delay:.1f}s", file=sys.stderr)
        time.sleep(delay)


def github_json(url):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "SFW-patched-builds"}
    # Never attach the API token to raw content or other hosts.
    if urlsplit(url).hostname == "api.github.com" and os.environ.get("GH_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GH_TOKEN']}"
    return json.loads(read_url(Request(url, headers=headers)))


def upstream(endpoint):
    return github_json(f"https://api.github.com/repos/{UPSTREAM}/{endpoint}")


def published_tags():
    tags = []
    page = 1
    while True:
        releases = github_json(
            f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/releases?per_page=100&page={page}"
        )
        tags.extend(release["tag_name"] for release in releases if not release["draft"])
        if len(releases) < 100:
            return tags
        page += 1


def plan_release(selected, published_tags):
    tag = selected["tag_name"]
    commit = upstream(f"commits/{tag}")["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise RuntimeError("Could not resolve the upstream tag to a commit")
    request = Request(
        f"https://raw.githubusercontent.com/{UPSTREAM}/{commit}/go.mod",
        headers={"User-Agent": "SFW-patched-builds"},
    )
    tailscale_version = dependency_version(read_url(request).decode("utf-8"))
    variant = select_variant(tailscale_version)
    release_tag = f"sfw-{tag}-pr12-{build_fingerprint(variant)}-{commit[:8]}-auto1"
    return {
        "build": str(release_tag not in published_tags).lower(),
        "tag": tag,
        "commit": commit,
        "release_tag": release_tag,
        "prerelease": str(selected["prerelease"]).lower(),
        "tailscale_version": tailscale_version,
        "patch_variant": variant["name"],
    }


def main():
    requested = os.environ.get("REQUESTED_TAG", "").strip()
    channel = os.environ.get("RELEASE_CHANNEL", "stable")
    if requested and not TAG.fullmatch(requested):
        raise ValueError("Expected a tag such as v1.14.5 or v1.15.0-alpha.14")
    endpoint = f"releases/tags/{quote(requested, safe='')}" if requested else (
        "releases?per_page=100"
    )
    releases = upstream(endpoint)
    selected = select_release([releases] if requested else releases, channel, requested)
    if selected is None:
        outputs = {"build": "false", "reason": "No matching published SFW x64 installer"}
    else:
        outputs = plan_release(selected, published_tags())
    outputs["channel"] = channel
    print(json.dumps(outputs))
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
        for name, value in outputs.items():
            print(f"{name}={value}", file=file)


if __name__ == "__main__":
    main()
