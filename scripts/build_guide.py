"""把 docs 下的使用指南（Markdown）转成程序内「使用指南」页展示的中英双语静态网页。

用法：build\\runtime\\python\\python.exe scripts\\build_guide.py
手册改动后重新运行即可；打包脚本 build.ps1 也会自动执行。
"""
import re
import shutil
from pathlib import Path

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[1]
SOURCE_ZH = ROOT / "docs" / "OpenViking-Studio功能与操作指南.md"
SOURCE_EN = ROOT / "docs" / "OpenViking-Studio-Guide-EN.md"
SOURCE = SOURCE_ZH  # 兼容旧引用
IMAGE_DIR_NAME = "Studio指南配图"
OUTPUT_DIR = ROOT / "app" / "ui" / "guide"

# 只给手册作者看的章节，发布版去掉（同时兼容中英文标题）
INTERNAL_SECTION_PATTERN = re.compile(
    r"^## [^\n]*(?:实测范围|Tested Scope).*?(?=^## |\Z)", re.M | re.S
)
# 指向仓库内其他文档的链接，随程序发布后打不开
LOCAL_DOC_LINK_PATTERN = re.compile(r"^- \[[^\]]*\]\((?!https?://)[^)]*\.md\).*\n", re.M)

PAGE = """<!doctype html>
<html lang="{html_lang}">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
  body {{ margin: 0; padding: 4px 26px 40px; font: 13px/1.8 "Noto Sans SC", "Microsoft YaHei", system-ui, sans-serif; color: #1a1a1a; }}
  main {{ max-width: 960px; }}
  h1 {{ font-size: 20px; }}
  h2 {{ font-size: 17px; margin: 32px 0 12px; padding-bottom: 6px; border-bottom: 1px solid #e4e4e1; }}
  h3 {{ font-size: 14px; margin: 24px 0 8px; }}
  h4 {{ font-size: 13px; margin: 16px 0 6px; }}
  img {{ max-width: 100%; border: 1px solid #e4e4e1; }}
  table {{ border-collapse: collapse; margin: 10px 0; }}
  th, td {{ border: 1px solid #e4e4e1; padding: 6px 12px; text-align: left; vertical-align: top; }}
  th {{ background: #fafaf7; }}
  code {{ font-family: ui-monospace, Consolas, monospace; font-size: 12px; background: #f0f0ec; padding: 1px 5px; }}
  pre {{ background: #fafaf7; border: 1px solid #e4e4e1; padding: 12px 14px; overflow-x: auto; }}
  pre code {{ background: none; padding: 0; }}
  blockquote {{ margin: 10px 0; padding: 2px 14px; border-left: 3px solid #1a1a1a; background: #f6ffd0; }}
  a {{ color: #1a1a1a; }}
</style>
</head>
<body>
<main>
{body}</main>
</body>
</html>
"""


def render_guide(markdown_text: str, lang: str = "zh") -> str:
    """返回发布版使用指南的完整网页。"""
    published = INTERNAL_SECTION_PATTERN.sub("", markdown_text)
    published = LOCAL_DOC_LINK_PATTERN.sub("", published)
    body = MarkdownIt("commonmark", {"html": False}).enable("table").render(published)
    # 外部链接交给系统浏览器打开，避免在内嵌页面里跳走
    body = body.replace('<a href="http', '<a target="_blank" href="http')
    html_lang = "en" if lang == "en" else "zh-CN"
    title = "User Guide" if lang == "en" else "使用指南"
    return PAGE.format(body=body, html_lang=html_lang, title=title)


def main() -> None:
    if OUTPUT_DIR.exists():
        shutil.rmtree(OUTPUT_DIR)
    OUTPUT_DIR.mkdir(parents=True)
    zh_page = render_guide(SOURCE_ZH.read_text(encoding="utf-8"), lang="zh")
    (OUTPUT_DIR / "index.html").write_text(zh_page, encoding="utf-8")
    if SOURCE_EN.is_file():
        en_page = render_guide(SOURCE_EN.read_text(encoding="utf-8"), lang="en")
        (OUTPUT_DIR / "index_en.html").write_text(en_page, encoding="utf-8")
    shutil.copytree(SOURCE_ZH.parent / IMAGE_DIR_NAME, OUTPUT_DIR / IMAGE_DIR_NAME)
    print(f"使用指南已生成（中文 + 英文）：{OUTPUT_DIR}")


if __name__ == "__main__":
    main()
