# Local notes and mission documents

Use the same database and scope as your mission. Save one explicit note per decision. A preference needs a topic. A conflicting edit needs the current ID from recall.

```sh
python -m omniagent_runtime.archive --store demo.db --scope ops remember "Keep shipment amounts in EUR" --kind preference --topic currency
python -m omniagent_runtime.archive --store demo.db --scope ops recall shipment
python -m omniagent_runtime.archive --store demo.db --scope ops digest
```

Use `remember "..." --kind preference --topic currency --replace-id ID` to change the preference, `remember "..." --ttl 600` to expire an episode and `forget ID` to remove an item. TTL is in seconds. Expired items are cleared on recall or the next write in that scope. An identical preference without a replacement ID keeps its original expiry.

Recall uses case-insensitive words and individual Chinese characters. Literal matches rank first, followed by term overlap and preferences, with newest first for ties. The digest takes up to 120 characters from each matching note. Keep the ID for retrieval. These are excerpts. They can miss context. No model training or automatic approval is involved.

The host sets the database and scope. Scope separates records inside this API. Anyone with filesystem access can read SQLite directly. Protect the directory and backups. Deleting a note does not erase copies already written to mission traces, other databases or backups. The original key-value memory and this archive have different tables. No records are migrated automatically.

## Reading inputs

Use `from omniagent_runtime.archive import read_document` on a trusted local path. Text, CSV, TSV, Markdown and JSON use UTF-8. Install the documents extra for DOCX paragraphs and tables, visible XLSX sheets and PDF text layers. No OCR or layout verification is performed here. Each file is capped at 1 MiB and 128 KiB of extracted text. Excel accepts up to 12 visible sheets, each at most 2,000 rows and 32 columns, with no formulas or error cells. PDFs must have text on every page and at most 20 pages. Use ordinary trusted documents in an isolated host process. Parsing does not establish authenticity or enforce resource isolation.

跨会话使用相同的数据库和作用域。长期偏好需要显式写入，冲突时带原 ID 更新。摘要保留原文开头和记录 ID。文件与记忆仅提供上下文，权限仍由宿主策略决定。
