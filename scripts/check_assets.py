# -*- coding: utf-8 -*-
"""静态资源缓存戳记校验/刷新。

index.html 用 `?v=<sha256 前 10 位>` 引用 app.js / styles.css。加戳记是为了
绕开浏览器的启发式缓存（否则改了 app.js 但页面仍跑旧代码——本项目真实踩过
这个坑：改了 renderHero 却看到旧文案）。

data/model.json 不加戳记：它由 `fetch(url, {cache:'no-store'})` 抓取，浏览器
不会缓存；加戳记反而会让「重建 model.json」与「改 app.js」耦合在一起
（每次重建都得改 app.js 的常量，然后 app.js 的哈希又变，环环相扣）。

风险：戳记是手写常量，改了源文件却忘记更新戳记就会静默失效。所以不靠记性，
靠这个脚本校验：

    python scripts/check_assets.py          # 只校验，不一致时 exit=1
    python scripts/check_assets.py --fix    # 重新写入戳记
"""
import hashlib
import io
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(ROOT, "index.html")
APP = os.path.join(ROOT, "app.js")
CSS = os.path.join(ROOT, "styles.css")
MODEL = os.path.join(ROOT, "data", "model.json")

STAMP_LEN = 10


def sha10(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:STAMP_LEN]


def read(path):
    return io.open(path, encoding="utf-8").read()


def write(path, text):
    io.open(path, "w", encoding="utf-8", newline="").write(text)


def expected_stamps():
    return {
        "css": sha10(CSS),
        "app": sha10(APP),
    }


def apply_stamps(fix=False):
    """返回 (problems, changed)。fix=True 时写回文件。"""
    exp = expected_stamps()
    problems = []
    changed = False

    html = read(INDEX)
    for label, pattern, want, path in (
        ("styles.css", r'href="styles\.css\?v=([0-9a-f]{%d})"' % STAMP_LEN, exp["css"], CSS),
        ("app.js", r'src="app\.js\?v=([0-9a-f]{%d})"' % STAMP_LEN, exp["app"], APP),
    ):
        m2 = re.search(pattern, html)
        if not m2:
            problems.append("index.html 中找不到 %s 的带戳记引用" % label)
        elif m2.group(1) != want:
            problems.append("index.html %s 戳记 %s != 实际 %s" % (label, m2.group(1), want))
    if fix and problems:
        html_new = re.sub(r'href="styles\.css\?v=[0-9a-f]+"',
                          'href="styles.css?v=%s"' % exp["css"], html)
        html_new = re.sub(r'src="app\.js\?v=[0-9a-f]+"',
                          'src="app.js?v=%s"' % exp["app"], html_new)
        if html_new != html:
            write(INDEX, html_new)
            changed = True

    return problems, changed


def main(argv):
    fix = "--fix" in argv
    changed = False
    if fix:
        # 不动点迭代：改 app.js 的 MODEL_URL 戳记会改变 app.js 哈希，进而让
        # index.html 里的 app.js 戳记失效——一趟修不完，必须迭代到稳定。
        for _ in range(5):
            problems, ch = apply_stamps(fix=True)
            changed = changed or ch
            if not problems:
                break
    problems, _ = apply_stamps(fix=False)
    if problems:
        for p in problems:
            print("  - " + p)
        print("FAILED：静态资源戳记与实际文件不一致（用 --fix 刷新）")
        return 1
    exp = expected_stamps()
    print("OK：戳记一致  css=%s app=%s%s"
          % (exp["css"], exp["app"], "（已更新）" if changed else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
