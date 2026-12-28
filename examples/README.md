# 合成示例

`sample_book/` 里的四张图片由 Pillow 脚本合成，只用于本地验证 OCR、质量检查、插图插入和 Markdown 导出：

- `001.jpg`：合成封面（第一页默认按封面处理）；
- `002.jpg`：竖排正文页；
- `003.jpg`：彩色插图页（无正文）；
- `004.jpg`：竖排正文页。

文本是随意编写的日文示例句，不来自任何真实作品。可以直接用“仅解析”快速试跑：

```powershell
python main.py -i examples\sample_book -o examples\output --parse-only
```

另外两个文件是模板/格式示例，不是这本合成书的真实数据：

- [`character-notes.template.md`](character-notes.template.md)：人工人物资料/用语表模板，可用现有 `translation.style_notes_path` 或 `--style-notes` 指向填写后的 UTF-8 文本；
- [`translation_benchmark.example.json`](translation_benchmark.example.json)：固定样本回归评测 JSON 的合成格式示例；真实小说用例请放仓库外或 gitignored 的私有目录。
