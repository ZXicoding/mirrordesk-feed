# mirrordesk-feed

原文镜（MirrorDesk）的静态中转源：GitHub Actions 每 30 分钟抓取 `sources.json` 里的 X 白名单账号，
生成 `feed/latest.json` + 截图 + 头像，发布到 `gh-pages` 分支，由 GitHub Pages 提供 HTTPS 访问。

- Feed: `https://zxicoding.github.io/mirrordesk-feed/feed/latest.json`
- 截图: `https://zxicoding.github.io/mirrordesk-feed/feed/shots/<name>.png`
- 头像: `https://zxicoding.github.io/mirrordesk-feed/feed/avatars/<handle>.jpg|png`

手机端原文镜在没有 Clash 代理时，直接拉取该 feed 写入本地 SQLite（`INSERT OR IGNORE` 去重，保留首次抓取时间）。
本仓库只包含公开推文文本、截图与公开头像，不包含任何账号凭证。
