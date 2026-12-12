# GitHub 发布与分享指南

可以上传 GitHub。发布的是工具源码与空白配置模板，不是你自己的 API Key，也不是一个自动运行的云服务。本次没有创建 GitHub 仓库、设置远程地址或推送代码。

## 1. 优先使用已过滤的源码包

```powershell
.\.venv\Scripts\python.exe scripts\build_share.py
```

默认在项目的父目录生成 `image-generation-mcp-0.2.0-source.zip`。若已存在，脚本拒绝覆盖，可用 `--output` 指定新文件名。

打包白名单：源码、测试、维护脚本、手册、空白 .env.example、example JSON/TOML、依赖文件和 .gitignore。不包含 `.env`、config.json、output、.venv、Git 历史或个人媒体。

脚本检查已知当前 Key 是否出现在可分享文件中。它不是完整秘密扫描器；还有其他 Token、私有 URL 或个人内容时，必须人工审查。

## 2. 建议从干净目录发布

1. 解压源码 ZIP 到一个新的目录。
2. 阅读本清单并检查所有文件。
3. 确定要公开的许可证。当前没有替你选择 LICENSE；公开仓库不代表已经完成开源许可安排。
4. 在 GitHub 创建空仓库，名称可以用 `image-generation-mcp`。
5. 在解压目录中执行：

```powershell
git init
git add .
git diff --cached --name-only
git diff --cached
# 确认无秘密和私人数据后再提交
git commit -m "Initial image generation MCP"
git branch -M main
# 用你自己创建的仓库地址替换占位符
git remote add origin https://github.com/YOUR_NAME/image-generation-mcp.git
git push -u origin main
```

以上是你确认后执行的发布步骤，不会由出图 MCP 自动运行。若不熟悉 Git，也可以在空仓库网页上传过滤后的源码文件；不要上传整个本机工作目录。

## 3. 上传前检查清单

- [ ] `.env.example` 的 Key 字段为空。
- [ ] 不包含 `.env`、config.json、output、数据库、生成图片、日志和 .venv。
- [ ] 客户端配置示例只是路径示例，没有 Key。
- [ ] 没有其他供应商的凭据、账号隐私或签名下载 URL。
- [ ] `git diff --cached` 已人工检查；不是只相信 .gitignore。
- [ ] 没有把曾含有秘密的旧 Git 历史一起发布。
- [ ] 许可证选择、版权和依赖许可已由你确认。
- [ ] README 明确本地 stdio、实际支持范围、收费与隐私限制。

.gitignore 只影响尚未跟踪的文件；已经提交过的秘密不会因为后来忽略而自动消失。若 Key 意外泄露，先在服务端撤销/轮换，再处理仓库和历史；仅删除最新文件不够。

## 4. 别人怎样使用

对方下载源码 → 安装依赖 → 填写自己的 IMAGE_API_KEY/IMAGE_API_URL/IMAGE_MODEL → 在支持 MCP 的客户端注册 `image_generation` → 把 CLIENT_INSTRUCTIONS.md 交给 AI。

不要把你的 Key 作为仓库 Secret 共享给所有使用者。要做多人远程服务，必须另外设计认证、HTTPS、限流与租户隔离；本项目当前没有这些能力。

## 5. 官方资料

GitHub 秘密扫描： https://docs.github.com/en/code-security/secret-scanning/introduction/about-secret-scanning

从仓库移除敏感数据： https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository
