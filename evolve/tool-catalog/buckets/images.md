# 图片来源与下载

使用 `run_evolved(tool_name="download_image")`，该 active 工具仅支持两种动作：

- 网页候选：`{"action":"discover_candidates","page_url":"https://公开站点/合集"}`。提取页面 `img/srcset/source` 与 `og:image/twitter:image`，去重、限制最多 40 个并过滤不可公开解析的候选。仅返回链接，不会抓取每张原图，也不能保证候选是原图、可访问或有使用授权。
- 保存图片：`{"action":"download","url":"https://公开 CDN/image.jpg","destination":"host:desktop/把回忆拼好给你/素材/image.jpg"}`。目标必须位于已登记且 `write=true` 的 host root；可自动建立 root 内新子目录。每次操作需要用户确认；确认后会再次检查 host scope、root/目录身份和目标是否仍不存在。成功返回目标 URI、最终 URL、格式、MIME、字节数及 SHA-256。随后可用 `show_images` 展示本机文件。

网络：只接受 HTTP(S)，每跳 DNS 解析只接受全局可路由 IP；程序直接连接该次解析得到的 IP，而不是交给 HTTP 客户端再次解析，并忽略环境代理。重定向最多 5 次、每跳重验；按流读取并限制响应体 20 MiB，网页 HTML 上限 4 MiB。拒绝 localhost、私网、保留地址、metadata、非图片签名、与 Content-Type 不一致、路径穿越、链接/reparse ancestor、已存在目标。内容校验为受支持的 PNG/JPEG/GIF/WebP/BMP 的头部/容器标记，不等同完整图像解码。

发布使用同目录临时文件、fsync 与原子 hard-link 创建目标（不覆盖）。若目标文件系统不支持 hard link（某些 exFAT/网络盘/策略配置），工具会明确报 `atomic_publish_failed`，删除临时文件，不回退到可能覆盖的写法。操作后可校验返回 SHA-256 与本地文件。

安全边界：直连已解析 IP并显式 Host/TLS SNI，规避普通 DNS 二次解析和代理，但不提供网络命名空间级隔离，也不能防范被攻陷的路由/透明代理或运行时主机网络策略改变。Windows 上路径检查仍存在通用路径名解析与文件系统句柄之间的极窄竞态窗口（此实现非 NT `openat`/handle-relative 完整沙箱）；请勿把它描述成 OS 级隔离。未获取页面截图中的图片像素，也不支持需登录/cookie/JS 渲染的画廊。
