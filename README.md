# InterviewLoop

**用模拟面试找出简历中最容易被追问的地方，再回到项目记录里核实答案。**

[![License: MIT](https://img.shields.io/badge/license-MIT-167D67)](LICENSE)
![Windows](https://img.shields.io/badge/platform-Windows-2463A9)
![Python](https://img.shields.io/badge/python-3.10%2B-346B91)

InterviewLoop 是一款中文面试练习与复盘工具，提供 Windows 桌面悬浮窗、浏览器界面和命令行入口。适合技术面试准备、项目复习与个人知识库维护。

> **试试这道题**　简历里写了“解决重复占位”，面试官追问“两个请求同时抵达时，为什么不会都成功？”在示例中，候选人可以查到事务、唯一约束和并发测试记录，却没有生产环境吞吐量数据。复盘时，把可核实的实现与需要补测的指标分开。

## 一场练习怎么进行

1. **准备材料**　给面试官简历和岗位描述，给候选人项目笔记。支持 PDF、DOCX、Markdown 和纯文本。
2. **选择角色**　自己当候选人、自己当面试官，或让两个 AI 自动对练。可选事实核实、技术深挖和开放讨论。
3. **逐题复盘**　对照原答与当时的引用，检查新增数字、证据错配、未解释的取舍。可以只追溯一道题，也可以批量查找待核题。
4. **更新知识库**　把选中的证据整理成待核草稿。支持定位受管 Markdown 段落、预览差异、明确确认后写回和撤销。简历修改通过副本预览。
5. **独立复答**　把卡住的问题加入复习队列。先自己回答，再对照证据和历史记录。

## 快速开始

在 Windows 上安装 Python 3.10 或更高版本，确保 `python` 可从 PowerShell 调用。开发验证使用 Python 3.12。

```powershell
git clone https://github.com/lxhyk-work/InterviewLoop.git
Set-Location InterviewLoop
.\start.bat
```

首次启动会创建虚拟环境并安装依赖。在「设置」中填写 OpenAI 兼容的 Base URL、模型名和 API Key，点击「测试连接」。默认接口为 DeepSeek。模型调用可能产生费用。

**先用虚构示例跑三轮。** 完成上述配置后，在仓库根目录运行以下命令。文字对练不需要开启麦克风。

```powershell
.\cli.bat --list-scenarios
.\cli.bat --role auto --scenario backend_intern --rounds 3 --interviewer-dir examples/interviewer --candidate-dir examples/candidate
```

也可以打开「对练」，分别指定[面试官材料](examples/interviewer/resume.md)和[候选人材料](examples/candidate/project.md)。若只想使用浏览器，运行 `.\.venv\Scripts\python.exe -m app.main --web`。

## 进阶功能

| 功能 | 入口或配置 |
| --- | --- |
| 正式知识库 | [本地项目、简历与检索设置](docs/local-library.md) |
| 历史溯源 | 「记录」→ 选择场次 →「追溯项目记录」。本机聊天归档默认关闭 |
| 语音练习 | 分离系统回环与麦克风，在本机使用 faster-whisper 转写。首次使用可能下载模型 |
| 多助手协作 | 通过 [MCP 服务](docs/local-library.md#mcp) 共用资料与建议箱 |
| 开发与测试 | [贡献指南](AGENTS.md) |

## 数据边界

- 配置保存在 `config.json`，资料、录音、索引、复盘与备份位于 `data/`。这些文件默认由 Git 忽略，请勿提交。
- 本地检索无需调用大模型。发起模型请求时，问题、转写和相关材料可能发送至所选服务。查找公开论文会向 arXiv 发送检索词。
- 面试官和候选人初始材料分开。对话中说出的内容可能被对方看到。启用音频采集前请取得参与者同意，遵守面试规则。
- 应用为个人本机使用设计。请勿将 HTTP 服务暴露到公网。详见 [Security & Privacy](SECURITY.md)。

## 许可证

项目代码采用 [MIT License](LICENSE)。第三方依赖、模型和用户提供的材料各自适用其许可。仓库不包含模型权重或真实面试记录。
