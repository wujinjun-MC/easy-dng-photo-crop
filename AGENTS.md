# Easy DNG photo crop

Basic Info & Goals | 基本信息和目标:
- A easy-to-use .dng photo crop tools

Environments | 环境:
- Python 3.11, 3.12, 3.13 and 3.14; conda

Directory Structure (Agent Workspace) | 文件夹结构 (Agent工作空间):
- "src/": Top-level directory for codes.
- "AGENTS.md" (this file): Including basic information of this project, file tree, writing/coding style and other requirements for AI Agents. If this file is in git, check if updates exist via git status.
- "PROGRESS.md": Current progress. Agents must update this file after operations. (Template: PROGRESS_SAMPLE.md)
- ... (Add if needed)

Code Style | 代码风格:
- Variable naming: snake case (e.g. X_train, f1_score)
- Multi-line arguments (when argument count >= 3), except in `def func()`. Example:
    ```python
    X_train, X_test, y_train, y_test = train_test_split(
        X,
        y,
        test_size=0.20,
        random_state=RANDOM_STATE,
        stratify=y
    )
    def myfunc(X_train, X_test, y_train, y_test):
        pass
    ```
    - Don't be multi-line if the arguments are all positional and simple. Example:
        ```python
        candidate_features = rbf_features(candidates, centres, bandwidth)
        ```
        - Continue using multi-line if complex. Example:
            ```python
            for model_name, predictions, probabilities in zip(
                ["Logistic Regression", "Always Standard (0)"],
                [y_pred_baseline, y_pred_all_major],
                [y_pred_baseline_proba, y_pred_all_major_proba]
            ):
                pass
            ```
- Indent by 4 spaces.

Version Control | 版本控制:
- "git commit" after each operation. Commit message format: `[MM-DD HH:mm UTC] MESSAGE | Changed files: CHANGED_FILES_COUNT`

Subagents | 子代理:
- Recommended to use when there are tasks to do simultaneously
- Use strong/frontier models for planning, complex decisions and difficult parts; Use lightweight models for actioning
- May also call other agents/harnesses from CLI (e.g. claude, codex, agy)
- Examples (strong/frontier + lightweight):
    - GPT-6.3 Astra (High) + GPT-6.2 Sol (High/Medium)
    - GPT-6.2 Sol (High) + GPT-6.1 Terra (High/Medium)
    - Gemini 4 Neon (High) + Gemini 4 Hydrogen (Medium)
    - Gemini 4 Carbon (High) + Gemini 4 Neon (Medium)
    - Claude Opus 5.5 (Medium) + Gemini 4 Neon (Medium)
    - Gemini 4 Neon (High) + DeepSeek-V4.1-Flash
