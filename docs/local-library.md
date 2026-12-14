# 本地资料和项目溯源

上传模式无需准备目录。需要管理长期项目笔记时，可按以下结构建立本地资料库。三个槽位为内置示例，分别对应后端、训练和具身方向。每个目录可以只放一份 `01-项目笔记.md`。

```text
data/
  library/
    01-Backend/
    02-Train-Lab/
    03-Robotics/
  resumes/
    LLM-PostTraining/main.tex
    Embodied-Agent/main.tex
  projects/
    backend/
    trainlab/
    embodied/
```

正式知识库读取项目目录第一层以数字开头的 Markdown 文件。简历预览需要可信的 LaTeX 文件。编译检查需要本机能运行 `tectonic`。仅在需要本地语义检索时运行 `.\.venv\Scripts\python.exe -m app.kb.vectors` 下载模型。

## 使用已有目录

在同一个 PowerShell 窗口设置需要的变量再启动。未设置的变量沿用上面的默认目录。项目文件检索与知识库使用不同目录，避免把日志直接写入正式笔记。

```powershell
$env:INTERVIEWLOOP_LIBRARY = 'D:\Interview\library'
$env:INTERVIEWLOOP_RESUMES = 'D:\Interview\resumes'
$env:INTERVIEWLOOP_PROJECT_BACKEND = 'D:\Projects\booking-service'
.\start.bat
```

其他两个项目路径使用 `INTERVIEWLOOP_PROJECT_TRAINLAB` 和 `INTERVIEWLOOP_PROJECT_EMBODIED`。选择项目目录后，应用会按需读取部分报告、脚本和日志，每个项目最多选取 300 个文件，每个文件最多 3 MiB。

## 选择是否读取对话

默认仅读取所选项目文件。如果确实需要查阅与该目录匹配的本机 Codex 和 Antigravity 桌面归档，可在启动前设置 `$env:INTERVIEWLOOP_HISTORY = '1'`。请指向具体项目，避免使用用户主目录或整块磁盘。

在「记录」打开历史面试。选择「本机追溯待核题」批量查找，或展开某题下的「追溯项目记录」。选中 1–3 条依据后检查统计范围、版本和关联性，再带入复盘建议。AI 过去的回答仍须核实。没有命中也可能是因为会话缺失、目录不匹配或归档格式变化。

关闭服务后，清除该变量即可在下次启动时禁用历史读取。要清除旧索引，退出应用后移除 `data/retrieval/memory.sqlite3` 及其同名 `-wal`、`-shm` 文件。已手动存入建议箱的摘录需要另行管理。

## MCP

在支持 stdio 的客户端中配置 `career_tools.py`。把下面的路径换成你的绝对路径。若已指定自定义知识库，MCP 客户端也要传入相同的环境变量。

```json
{
  "mcpServers": {
    "career-library": {
      "command": "D:\\InterviewLoop\\.venv\\Scripts\\python.exe",
      "args": ["D:\\InterviewLoop\\career_tools.py"]
    }
  }
}
```

先用 `career_status` 检查本机资料。`career_search` 查询正式笔记，`career_resume` 读取指定方向的简历。`career_propose`、`career_inbox` 和 `career_set_state` 管理建议箱。仅连接可信客户端，建议状态不会直接触发知识库写回。
