"""Check the official stable release; optionally notify through a GitHub Issue."""

import argparse
import json
import os
import re
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


DOWNLOAD_URL = "https://www.tbtool.cn/download/"
BASELINE_FILE = Path(__file__).resolve().parents[1] / ".github/tbtool-version.txt"
VERSION_RE = re.compile(r"20[0-9]{2}\.(?:0[1-9]|1[0-2])(?:\.[0-9]+)*")
MARKER_RE = re.compile(r"^<!-- tbtool-version:([0-9.]+) -->\s*$", re.MULTILINE)


class PageText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = max(0, self.hidden - 1)
        self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def version_key(version):
    if not VERSION_RE.fullmatch(version):
        raise ValueError(f"无效的正式版版本号：{version!r}")
    parts = [int(part) for part in version.split(".")]
    while parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def extract_version(html):
    parser = PageText()
    parser.feed(html)
    versions = set(re.findall(
        r"最新版本\s*[:：]\s*([0-9]+(?:\.[0-9]+)+)(?![0-9.])",
        "".join(parser.parts),
    ))
    if len(versions) != 1:
        raise ValueError("下载页未找到唯一的“最新版本”标记，请检查网页结构。")
    version = versions.pop()
    version_key(version)
    return version


def fetch(url, *, token=None, payload=None):
    headers = {"User-Agent": "tbtool-unofficial-release-version-monitor"}
    data = None
    if token:
        headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = Request(url, data=data, headers=headers)
    # Retry reads only: retrying a successful but timed-out POST could duplicate an Issue.
    attempts = 3 if payload is None else 1
    for attempt in range(attempts):
        try:
            with urlopen(request, timeout=30) as response:
                return response.read().decode("utf-8-sig")
        except HTTPError as error:
            error.close()
            if error.code not in {429, 500, 502, 503, 504} or attempt == attempts - 1:
                raise RuntimeError(f"请求失败：HTTP {error.code}，{url}") from error
        except (URLError, TimeoutError) as error:
            if attempt == attempts - 1:
                raise RuntimeError(f"网络请求失败：{url}，{error}") from error
        time.sleep(2 ** (attempt + 1))


def notify_update(version, baseline, repository, token, api_url):
    issues_url = f"{api_url.rstrip('/')}/repos/{repository}/issues"
    known_version = baseline
    page = 1
    while True:
        issues = json.loads(fetch(
            f"{issues_url}?state=all&per_page=100&page={page}", token=token,
        ))
        for issue in issues:
            # Only the workflow's own notifications are trusted as stored state.
            if "pull_request" in issue or issue.get("user", {}).get("login") != "github-actions[bot]":
                continue
            for match in MARKER_RE.finditer(issue.get("body") or ""):
                recorded_version = match.group(1)
                if not VERSION_RE.fullmatch(recorded_version):
                    continue
                if version_key(recorded_version) > version_key(known_version):
                    known_version = recorded_version
        if len(issues) < 100:
            break
        page += 1

    if version_key(version) <= version_key(known_version):
        return known_version, None

    body = (
        f"<!-- tbtool-version:{version} -->\n\n"
        "图吧工具箱官方下载页发现新的正式版本\n\n"
        f"- 上次记录版本：`{known_version}`\n"
        f"- 当前正式版本：`{version}`\n"
        f"- 官方下载页：{DOWNLOAD_URL}\n\n"
        "请检查官方更新，并按需同步本仓库的分发文件\n\n"
        "此 Issue 由 GitHub Actions 自动创建\n"
    )
    issue = json.loads(fetch(issues_url, token=token, payload={
        "title": f"图吧工具箱发布新版本：{version}",
        "body": body,
    }))
    return known_version, issue["html_url"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--notify", action="store_true", help="发现新版本时创建 GitHub Issue")
    args = parser.parse_args()

    baseline = BASELINE_FILE.read_text(encoding="utf-8").strip()
    version_key(baseline)
    version = extract_version(fetch(DOWNLOAD_URL))
    known_version, issue_url = baseline, None
    if args.notify:
        repository = os.environ.get("GITHUB_REPOSITORY")
        token = os.environ.get("GITHUB_TOKEN")
        if not repository or not token:
            raise ValueError("--notify 需要 GITHUB_REPOSITORY 和 GITHUB_TOKEN 环境变量。")
        known_version, issue_url = notify_update(
            version, baseline, repository, token,
            os.environ.get("GITHUB_API_URL", "https://api.github.com"),
        )

    if issue_url:
        result = f"已创建更新通知：{issue_url}"
    elif args.notify:
        result = "没有尚未通知的新版本。"
    else:
        result = "本地只读检查完成；使用 --notify 可启用 Issue 通知。"
    report = (
        f"当前正式版本：`{version}`\n\n"
        f"已记录版本：`{known_version}`\n\n{result}\n"
    )
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write("## 图吧工具箱版本检查\n\n" + report)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, KeyError) as error:
        print(f"版本检查失败：{error}", file=sys.stderr)
        sys.exit(1)
