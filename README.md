# 对照台静态文字版部署包

单文件静态页，无语音、无外部依赖（无 CDN/图片/字体请求），手机打开不闪退：
默认看「被删民生/审查」，可切「全部」、搜索、点标题展开正文（有缓存全文显示全文，
否则仅摘要+原文链接）、大字切换、全屏。列表真分页（每页 30 条，上一页/下一页）、A-/A+ 字体调节、每条「已看完」自动隐藏不恢复、点标题跳独立正文页（语义化，Edge 可大声朗读）、全局 TOP 置顶、正文已看完置顶点了回主页。

## 文件

| 文件 | 说明 | 部署时要不要上传 |
|---|---|---|
| `index.html` | 单文件页面，数据已内嵌（约 2.6 MB，服务器 gzip 后约 1.0 MB） | **只上传这一个就够** |
| `data.json` | 全量数据导出（事件+正文缓存全表，约 8.2 MB），页面不读它 | 不必；上传等于把全量数据也公开 |
| `build.py` | 构建脚本（自动排序：有全文排前、无全文放后） | 源码存档 |
| `auto_buffer.py` | 自动维护前100全文缓冲：补抓→排序重建→自检→推送→公链实测 | 源码存档 |
| `buffer_refill.py` | 前100+30余量全文补抓（质量门/退避重试） | 源码存档 |
| `quality.py` | 正文质量门（去广告/串文判定） | 源码存档 |
| `duizhaotai-buffer.timer/.service` | 每天北京时间06:30更新一次 | 源码存档 |
| `README.md` | 本说明 | 不必 |

数据口径：`app.db` 的 `board_snapshots` 最新快照事件 + `article_cache` 正文缓存
（库里没有 articles 表，正文在 article_cache.paragraphs）。
本次导出：983 事件 / 484 被删民生·审查 / 193 条有缓存全文 / 790 条仅摘要 /
1060 条原文链接；article_cache 全表 867 条（650 条有正文）一并导出在 data.json。
静态版每天北京时间06:30自动更新一次（auto_buffer.py 纯脚本：补抓前100全文缓冲、自动排序、自检、推送）。已看完同步看板并永久删除（看板内直删，静态经回传队列拾取）。

## ⚠️ 公开前先想清楚

内容是国内审查封锁/被删内容存档。**部署到任何公开托管 = 任何人拿到网址都能看**，
搜索引擎也可能收录。GitHub 仓库设私有不等于网站私有（GitHub Pages 免费版站点仍是公开的）。
只想自己看：优先 Cloudflare Pages + Cloudflare Access（邮箱验证码登录），
或只在本机/手机本地打开 index.html，不上网。

## 本地预览（不上网）

- 直接双击/用浏览器打开 `index.html` 即可（file:// 可用）。
- 或在本目录跑 `python3 -m http.server 8000`，浏览器开 http://localhost:8000

## 部署方式一：Cloudflare Pages（推荐，可加访问控制）

1. 注册/登录 https://dash.cloudflare.com → Workers & Pages → Create → Pages →
   Upload assets（直接上传，不用连 Git）。
2. 项目名随便填（如 duizhaotai），把 `index.html` 拖进去 → Deploy。
3. 得到 `https://<项目名>.pages.dev` 网址。
4. 加访问控制（强烈建议）：Zero Trust → Access → Applications → Add →
   Self-hosted，域名填上面的 pages.dev，策略只允许自己的邮箱。
5. 更新内容：重新跑 build.py 后，在 Pages 项目里 Create new deployment 再传一次 index.html。

## 部署方式二：Netlify（拖拽最简单）

1. 注册/登录 https://app.netlify.com → Add new site → Deploy manually。
2. 把 `index.html` 拖进上传区（或把只含 index.html 的文件夹拖进去）。
3. 得到 `https://<随机名>.netlify.app` 网址，可在 Site settings 改名。
4. 访问控制：免费版无站点密码（付费功能）；介意公开就别用，或改走 Cloudflare。
5. 更新：Deploys 页重新拖一次新版 index.html。

## 部署方式三：GitHub Pages

1. GitHub 新建仓库（如 duizhaotai-static），把 `index.html` 传到仓库根目录
   （网页端 Add file → Upload files 即可，不用命令行）。
2. 仓库 Settings → Pages → Source 选 Deploy from a branch，分支 main、目录 / (root) → Save。
3. 等 1–2 分钟，网址为 `https://<用户名>.github.io/duizhaotai-static/`。
4. 注意：免费版 Pages 站点**公开**，仓库私有也挡不住站点公开；不想公开别选这个。
5. 更新：重新上传覆盖 index.html 并提交。

## 重新导出（原库数据变了以后）

```bash
cd ~/workspace/duizhaotai-static
python3 build.py            # 默认读 ~/workspace/ts-spaces/mei-ri-xin-wen-kan-ban/app.db（只读）
# 或指定库：python3 build.py /path/to/app.db
```

跑完会打印条数与文件大小，重新上传 index.html 即可。

## 状态

本包只生成在本地，未公开、未推送、未部署。等确认后再按上面任一方式上线。
