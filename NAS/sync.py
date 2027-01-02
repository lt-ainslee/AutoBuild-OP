#!/usr/bin/env python3
"""从 GitHub Actions 拉取已编译的 opkg 软件库。

只接受本仓库 (非 fork) 指定分支上成功的编译; 下载后校验 GitHub 提供的摘要
以及索引中每个 ipk 的 SHA256, 全部通过才切换为正式目录。
"""
import hashlib
import json
import os
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

PREFIX = "opkg-repo-"
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
FILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+~-]*")
INDEX_FILES = {"Packages", "Packages.gz", "Packages.sig"}
TRUSTED_EVENTS = {"push", "schedule", "workflow_dispatch"}
MAX_BYTES = 8 * 1024**3


def log(msg):
    print(time.strftime("%F %T"), msg, flush=True)


class Sync:
    def __init__(self, env):
        self.api = env.get("GITHUB_API", "https://api.github.com").rstrip("/")
        self.repo = env["GITHUB_REPO"]
        self.token = env["GITHUB_TOKEN"]
        self.branch = env.get("BRANCH", "master")
        self.workflow = env.get("WORKFLOW", "AutoBuild-x86_64.yml")
        self.keep = max(1, int(env.get("KEEP", "5")))
        self.pinned = set(env.get("PINNED", "").replace(",", " ").split())
        self.data = Path(env.get("DATA_DIR", "/data"))

    def open(self, url):
        req = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json", "User-Agent": "opkg-repo-sync"})
        # 不随重定向转发, 避免把令牌发给对象存储
        req.add_unredirected_header("Authorization", f"Bearer {self.token}")
        return urllib.request.urlopen(req, timeout=60)

    def get(self, path):
        with self.open(f"{self.api}/repos/{self.repo}/{path}") as r:
            return json.load(r)

    def candidates(self):
        """由新到旧返回最多 KEEP 个可信的软件库。"""
        query = urllib.parse.urlencode(
            {"branch": self.branch, "status": "success", "per_page": 50})
        found = []
        for run in self.get(f"actions/workflows/{self.workflow}/runs?{query}")["workflow_runs"]:
            head = (run.get("head_repository") or {}).get("full_name", "")
            if (run["event"] not in TRUSTED_EVENTS or run["head_branch"] != self.branch
                    or head.lower() != self.repo.lower()):
                continue
            for art in self.get(f"actions/runs/{run['id']}/artifacts?per_page=100")["artifacts"]:
                name = art["name"]
                rid = name[len(PREFIX):]
                if name.startswith(PREFIX) and ID_RE.fullmatch(rid) and not art["expired"]:
                    found.append((rid, art))
            if len(found) >= self.keep:
                break
        return found[:self.keep]

    def fetch(self, rid, art):
        log(f"下载 {rid} ({art['size_in_bytes'] / 1e6:.0f} MB)")
        tmp = self.data / f".tmp-{rid}"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        try:
            archive = tmp / "archive.zip"
            digest, size = hashlib.sha256(), 0
            with self.open(art["archive_download_url"]) as r, archive.open("wb") as f:
                while chunk := r.read(1 << 20):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise ValueError("下载内容过大")
                    digest.update(chunk)
                    f.write(chunk)
            if art.get("digest") != f"sha256:{digest.hexdigest()}":
                raise ValueError("压缩包摘要不匹配")
            out = tmp / "repo"
            out.mkdir()
            extract(archive, out)
            count = verify(out)
            out.chmod(0o755)
            out.rename(self.data / rid)
            # 按发布时间排序和清理
            created = time.mktime(time.strptime(art["created_at"], "%Y-%m-%dT%H:%M:%SZ"))
            os.utime(self.data / rid, (created, created))
            log(f"完成 {rid}: {count} 个软件包")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def prune(self):
        dirs = sorted((d for d in self.data.iterdir()
                       if d.is_dir() and ID_RE.fullmatch(d.name) and (d / "Packages.sig").is_file()),
                      key=lambda d: d.stat().st_mtime, reverse=True)
        for d in [d for d in dirs if d.name not in self.pinned][self.keep:]:
            log(f"清理旧版本 {d.name}")
            shutil.rmtree(d)

    def run(self):
        ok = True
        for tmp in self.data.glob(".tmp-*"):
            shutil.rmtree(tmp, ignore_errors=True)
        for rid, art in self.candidates():
            if (self.data / rid).exists():
                continue
            try:
                self.fetch(rid, art)
            except Exception as e:
                ok = False
                log(f"跳过 {rid}: {e}")
        if ok:
            self.prune()
        return ok


def extract(archive, out):
    with zipfile.ZipFile(archive) as z:
        infos = z.infolist()
        if sum(i.file_size for i in infos) > MAX_BYTES:
            raise ValueError("解压内容过大")
        for i in infos:
            if not FILE_RE.fullmatch(i.filename) or not (
                    i.filename in INDEX_FILES or i.filename.endswith(".ipk")):
                raise ValueError(f"意外的文件: {i.filename!r}")
            target = out / i.filename
            with z.open(i) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            target.chmod(0o644)


def verify(repo):
    """校验索引中每个软件包, 返回数量。签名由路由器上的 opkg 校验。"""
    for name in INDEX_FILES:
        if not (repo / name).is_file():
            raise ValueError(f"缺少 {name}")
    count = 0
    for block in (repo / "Packages").read_text("utf-8").split("\n\n"):
        fields = dict(l.split(": ", 1) for l in block.splitlines()
                      if ": " in l and not l.startswith(" "))
        if "Package" not in fields:
            continue
        name = fields["Filename"]
        if not FILE_RE.fullmatch(name):
            raise ValueError(f"索引中的文件名异常: {name!r}")
        with (repo / name).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != fields["SHA256sum"]:
                raise ValueError(f"软件包校验失败: {name}")
        count += 1
    if not count:
        raise ValueError("索引为空")
    return count


def main():
    sync = Sync(os.environ)
    once = "--once" in sys.argv
    interval = max(300, int(os.environ.get("INTERVAL", "3600")))
    while True:
        try:
            ok = sync.run()
        except Exception as e:
            ok = False
            log(f"同步失败: {e}")
        if once:
            return 0 if ok else 1
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
