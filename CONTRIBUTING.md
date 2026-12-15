# 参与开发

建议先用首页示例定位问题。提交 [Issue](https://github.com/Xiexie-zi/BiliStudyDesk/issues/new/choose) 时描述操作、预期结果、实际结果和版本。安全问题请走 [私密报告](SECURITY.md)。

## 本地开发

在仓库根目录用 Python 3.11–3.13 创建虚拟环境。Windows 用 `.venv\Scripts\activate`，Linux 用 `source .venv/bin/activate` 激活后运行以下命令。

```sh
python -m pip install -e ".[dev]"
python -m pip check
python -m pytest -q
python -m app --no-browser
```

测试以临时目录隔离数据库，使用模拟的字幕、模型、采集器以及本机 HTTP 服务。无需 B 站会话、平台访问许可、模型密钥或模型权重。不要让测试联系真实站点或付费接口。修改页面后请用 Node.js 对修改的 JS 运行 `node --check`，在浏览器中走一遍示例导入、查询和 ZIP 下载。开发运行可将环境变量 `BILISTUDY_HOME` 指向独立的可写目录，不要和个人数据共用。

## 代码入口

| 位置 | 职责 |
| --- | --- |
| `app/__main__.py`, `app/main.py` | 本机单实例启动、路由、权限和配置 |
| `app/parsers.py`, `app/quick_start.py` | 解析输入、检查页码、选择分集 |
| `app/task_manager.py`, `app/batch_runner.py` | 排队、文本复用、重试、取消与恢复 |
| `app/bilibili_adapter.py`, `app/transcriber.py` | 站点访问边界、字幕格式和本地音频转写 |
| `app/episode_notes.py`, `app/llm_client.py`, `app/model_protocols.py` | 分段整理、要点定位、模型协议、整批导出 |
| `app/static/` | 无前端构建步骤的工作台 |
| `app/db.py`, `app/review_service.py`, `app/exporter.py` | 本地持久化、课程卡审阅与导出 |

## 拉取请求

- 一次解决一个问题，写清测试方式。修复缺陷时加一个能复现的测试。
- 保持默认本地使用、站点权限不持久化和受限时停止。请勿提交规避登录、付费、验证码或风控的功能。
- 数据库迁移要向后兼容。避免将密钥写入异常、响应、日志和导出内容。请检查 `git diff --cached`。
- 只贡献你有权按 [MIT](LICENSE) 发布的代码和素材。新增依赖时检查许可、说明用途并更新第三方声明。
