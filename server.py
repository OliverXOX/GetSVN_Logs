# -*- coding: utf-8 -*-
"""
SVN 提交记录分析工具 · v2.1
修复：
- diff 文件名乱码（用 log xml 的 UTF-8 文件名替换 Index 行）
- 指定文件时，只分析该文件的改动（不再展示整个目录）
"""
import subprocess
import re
import sys
import os
import json
import webbrowser
import threading
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PORT = 8765
VERSION = "2.1.2"

# ---------------- svn 基础 ----------------

def find_svn_exe():
    try:
        subprocess.run(["svn", "--version", "--quiet"], capture_output=True, check=True)
        return "svn"
    except Exception:
        pass
    for c in [
        r"C:\Program Files\SlikSvn\bin\svn.exe",
        r"C:\Program Files (x86)\SlikSvn\bin\svn.exe",
        r"C:\Program Files\TortoiseSVN\bin\svn.exe",
        r"C:\Program Files (x86)\TortoiseSVN\bin\svn.exe",
    ]:
        if os.path.exists(c):
            return c
    return None


SVN_EXE = find_svn_exe()


def run_svn_bytes(args, cwd):
    result = subprocess.run([SVN_EXE] + args, capture_output=True, cwd=cwd)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode("utf-8", errors="replace").strip()[:500])
    return result.stdout


def svn_log(cwd, date_range):
    args = ["log", "-v", "--xml", "."]
    if date_range:
        args = ["log", "-r", date_range, "-v", "--xml", "."]
    return run_svn_bytes(args, cwd).decode("utf-8", errors="replace")


def svn_diff_rev(cwd, rev):
    # --force：部分 dtxml 文件被标记为 binary mime-type，默认 diff 会输出
    # "Cannot display: file marked as a binary type"，加 --force 强制输出文本 diff
    return run_svn_bytes(["diff", "--force", "-c", rev, "."], cwd).decode("utf-8", errors="replace")


# ---------------- 解析 ----------------

def parse_log_xml(xml_text):
    import xml.etree.ElementTree as ET
    root = ET.fromstring(xml_text)
    entries = []
    for e in root.findall("logentry"):
        msg = e.findtext("msg", default="")
        paths = []
        paths_el = e.find("paths")
        if paths_el is not None:
            for p in paths_el.findall("path"):
                full = (p.text or "").strip()
                paths.append({
                    "full": full,
                    "name": full.rsplit("/", 1)[-1],
                })
        entries.append({
            "revision": e.get("revision"),
            "author": e.findtext("author", default=""),
            "date": e.findtext("date", default=""),
            "msg": msg,
            "paths": paths,
        })
    return entries


def fmt_date(iso):
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %H:%M")
    except Exception:
        return iso


def truncate_msg(msg):
    idx = msg.find("-Author=")
    return (msg[:idx] if idx >= 0 else msg).strip()


def extract_key(line):
    """从变更行中提取'键'用于聚合判断是否同一值被多次修改"""
    for pat in [r'name="([^"]+)"', r'key="([^"]+)"', r'ID="([^"]+)"', r'id="([^"]+)"']:
        m = re.search(pat, line)
        if m:
            return m.group(1)
    return re.sub(r'"[^"]*"', '"…"', line.strip())[:80]


def fix_diff_filenames(diff_text, correct_names):
    """
    SlikSVN 的 diff 输出中，文件名会乱码为 ???（内容行正常）。
    用 log xml 中的正确文件名按出现顺序替换 Index 行。
    """
    idx = [0]

    def repl(m):
        i = idx[0]
        idx[0] += 1
        name = correct_names[i] if i < len(correct_names) else m.group(1)
        return f"Index: {name}"

    return re.sub(r"Index: (.+)", repl, diff_text)


def parse_diff(diff_text):
    """解析 svn diff 输出 → [{file, key, old, new}]"""
    changes = []
    cur_file = None
    old_buf, new_buf = [], []

    def flush():
        if old_buf or new_buf:
            old_s = "\n".join(old_buf).strip()
            new_s = "\n".join(new_buf).strip()
            if old_s or new_s:
                sample = new_s or old_s
                first_line = sample.split("\n")[0]
                changes.append({
                    "file": cur_file or "(未知文件)",
                    "key": extract_key(first_line),
                    "old": old_s,
                    "new": new_s,
                })
        old_buf.clear()
        new_buf.clear()

    for line in diff_text.splitlines():
        if line.startswith("Index: "):
            flush()
            cur_file = line[7:].strip()
        elif line.startswith("+++") or line.startswith("---"):
            continue
        elif line.startswith("+"):
            new_buf.append(line[1:])
        elif line.startswith("-"):
            old_buf.append(line[1:])
        else:
            flush()
    flush()
    return changes


# ---------------- 主流程 ----------------

def analyze(path, author, date_range):
    if SVN_EXE is None:
        raise RuntimeError("未找到 svn.exe，请安装 SlikSVN 或给 TortoiseSVN 补装 command line tools")

    path = os.path.abspath(path)
    if os.path.isdir(path):
        cwd = path
        target_file = None  # 目录模式：分析目录下所有改动
    else:
        cwd = os.path.dirname(path)
        target_file = os.path.basename(path)  # 文件模式：只分析该文件

    xml = svn_log(cwd, date_range)
    entries = parse_log_xml(xml)
    mine = [e for e in entries if f"-Author={author}" in e["msg"]]

    all_changes = []
    for e in mine:
        # 文件模式：该提交必须涉及目标文件
        if target_file is not None:
            involved_names = [p["name"] for p in e["paths"]]
            if target_file not in involved_names:
                continue
            correct_names = [p["name"] for p in e["paths"] if p["name"] == target_file]
        else:
            # 目录模式：只统计当前目录下的文件（log 的 paths 是仓库全路径）
            correct_names = [p["name"] for p in e["paths"]]

        try:
            diff_text = svn_diff_rev(cwd, e["revision"])
        except RuntimeError:
            continue

        diff_text = fix_diff_filenames(diff_text, correct_names)
        parsed = parse_diff(diff_text)

        # 文件模式：diff 结果再过滤一次，只保留目标文件
        if target_file is not None:
            parsed = [c for c in parsed if c["file"] == target_file]

        for c in parsed:
            all_changes.append({
                "revision": e["revision"],
                "date": fmt_date(e["date"]),
                "msg": truncate_msg(e["msg"]),
                **c,
            })

    groups = {}
    for c in all_changes:
        groups.setdefault((c["file"], c["key"]), []).append(c)
    for g in groups.values():
        g.sort(key=lambda x: int(x["revision"]))
        for i, c in enumerate(g):
            c["final"] = (i == len(g) - 1)
            c["mod_count"] = len(g)

    all_changes.sort(key=lambda x: (not x["final"], -int(x["revision"])))
    return {
        "total_commits": len(mine) if target_file is None else
                         len({c["revision"] for c in all_changes}),
        "total_changes": len(all_changes),
        "final_changes": sum(1 for c in all_changes if c["final"]),
        "changes": all_changes,
    }


# ---------------- HTTP 服务 ----------------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with open(os.path.join(BASE_DIR, "index.html"), "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif self.path == "/api/version":
            self._send(200, json.dumps({"version": VERSION}, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        if self.path == "/api/browse":
            return self.api_browse()
        if self.path != "/api/query":
            self._send(404, b"not found", "text/plain")
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            req = json.loads(self.rfile.read(length).decode("utf-8"))
            data = analyze(req["path"].strip(), req["author"].strip(),
                           req.get("dateRange", "").strip() or None)
            self._send(200, json.dumps({"ok": True, **data}, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        except Exception as ex:
            self._send(200, json.dumps({"ok": False, "error": str(ex)}, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

    def api_browse(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            req = json.loads(self.rfile.read(length).decode("utf-8"))
            mode = req.get("mode", "file")
            result = {"ok": False, "path": ""}

            def pick():
                import tkinter as tk
                from tkinter import filedialog
                root = tk.Tk()
                root.withdraw()
                root.attributes("-topmost", True)
                try:
                    if mode == "folder":
                        p = filedialog.askdirectory(title="选择工作副本目录")
                    else:
                        p = filedialog.askopenfilename(title="选择配置文件")
                    result["path"] = p or ""
                    result["ok"] = bool(p)
                finally:
                    root.destroy()

            t = threading.Thread(target=pick)
            t.start()
            t.join(timeout=300)
            self._send(200, json.dumps(result, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        except Exception as ex:
            self._send(200, json.dumps({"ok": False, "error": str(ex)}, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")


def main():
    if SVN_EXE is None:
        print("错误：未找到 svn.exe，请先安装 SlikSVN")
        sys.exit(1)
    server = HTTPServer(("127.0.0.1", PORT), Handler)
    print(f"服务已启动: http://127.0.0.1:{PORT}  (v{VERSION})")
    threading.Timer(0.5, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
