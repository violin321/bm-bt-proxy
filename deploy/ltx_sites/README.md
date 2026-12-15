# FANZA 和 LTX Library 本地搜索适配器

在仓库根目录运行。需要 Python 3.11+ 和本机 Google Chrome。

```sh
python -m pip install -r requirements.txt -r deploy/ltx_sites/requirements.txt
python -m uvicorn deploy.ltx_sites.main:app --host 127.0.0.1 --port 27831
```

在本机 BM-BT 添加两个通用 GET 源，关键词字段填 `keyword`，超时填 45 秒。

| 数据源 | 搜索地址 |
| --- | --- |
| FANZA | `http://127.0.0.1:27831/fanza/search` |
| LTX Library | `http://127.0.0.1:27831/ltxlib/search` |

输入完整番号，例如 `HNBR-018`、`IPX-811`。适配器读取详情页当前作品的复制按钮，可返回磁链和 ED2K。FANZA 使用搜索栏对应的查询页，LTX Library 按番号打开详情页。逐条保留资源标签；LTX 优选沿用 BM-BT 的明确无码标记要求。

如需普通登录会话，通过本地环境变量 `FANZA_SESSION_COOKIE` 或 `LTXLIB_SESSION_COOKIE` 传入各站自己的 `name=value; name2=value2`。会话只注入对应网站的浏览器上下文，每次搜索后关闭。不要把值填入 BM-BT 通用请求头。适配器遇到站点拒绝访问时返回上游错误。

### FlareSolverr 与 FANZA 直连接口

`FLARESOLVERR_URL`（如 `http://flare:8191`）开启 Cloudflare 校验：适配器先向 FlareSolverr 取回该站的 clearance Cookie 和 UA，缓存 900 秒，再注入 Chromium 上下文；页面仍被拦截时丢弃缓存重试一次。`FLARESOLVERR_SITES` 指定启用站点，默认 `fanza`。

FANZA 实时查询默认走 `FANZA_API`（默认 `https://api.sukebei.cv`）：先完成站方 `tick` 工作量证明换取会话 Cookie（额度 30 次 / 1800 秒），再请求 `/v1/ui/res?code=番号` 取回磁链与 ED2K 列表，按标签映射 `uc`。该接口对同 IP 的高频请求会返回 `IP_LOGIN_REQUIRED`，此时适配器返回 502 并提示需要登录会话或稍后重试。

LTX Library 也支持从本机 Orca 中已打开的作品页导入。先运行 `orca tab list` 找到该页的 ID，再执行：

```sh
python -m deploy.ltx_sites.import_page PAGE_ID IPX-811
```

同番号再次导入会原子替换本地快照。查询时优先使用快照，缺少快照时才实时访问。默认保存在 Git 忽略的 `.preview-data/ltx-sites/`，可用 `LTX_SNAPSHOT_DIR` 指定目录。导入与服务应使用同一个目录。

### OVH 使用本地资源库

在能正常访问 FANZA 的本机运行 `python -m deploy.ltx_sites.export_fanza HNBR-018`。LTX Library 沿用上面的作品页导入命令。将快照目录的内容同步到服务端，保留 `fanza/` 子目录。例如：

```sh
rsync -rt .preview-data/ltx-sites/ "$SNAPSHOT_DEST/"
```

`SNAPSHOT_DEST` 为自己的 SSH 目标目录。服务端挂载该目录并设置 `LTX_SNAPSHOT_DIR` 和 `LTX_SNAPSHOT_ONLY=1`，启动同一个 uvicorn 服务即可。此模式只需要 BM-BT 的 Python 依赖，查询不会启动浏览器。已导入番号返回 `mode=snapshot`，尚未导入返回空数组和 `mode=snapshot_miss`。再次导出并同步同一番号即可更新已有条目。
