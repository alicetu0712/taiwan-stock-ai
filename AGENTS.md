# AGENTS.md — 開發規範

## 1. Production WorkingDirectory 保護

**Production WorkingDirectory** = `/Users/alicetu/Desktop/Antigravity/stock_platform`
**launchd plist** = `~/Library/LaunchAgents/com.stock-platform.hybrid-cron.plist`
（指向 `scripts/hybrid_shadow_cron_integrated.py`）

### 規則

- Production WorkingDirectory **只能停留在 `main`**。
- 除合併部署外，**不得在此目錄執行 `git checkout` 切換分支**。
- 每次工作結束前，確認：
  ```
  git branch --show-current   # 應為 main
  git log --oneline -1        # 應為最新 main SHA
  git status --porcelain      # 應無輸出（clean）
  ```

## 2. 所有開發在獨立 git worktree 進行

**任何開發、測試、分支切換**，一律在獨立 worktree 或另一個 clone 執行：

```bash
# 建立 worktree（在 production 目錄外）
git worktree add ../worktree_<branch_name> <branch_name>

# 在 worktree 內工作
cd ../worktree_<branch_name>
# ... 開發、測試、commit、push ...

# 完成後移除 worktree
cd /Users/alicetu/Desktop/Antigravity/stock_platform
git worktree remove ../worktree_<branch_name>
```

**禁止**：
- 在 production 目錄以 `git checkout` 切換到 feature branch
- 在 production 目錄做任何開發性 commit（只允許 merge/deploy）

## 3. 合併部署流程

只有以下情況才在 production 目錄操作：

```bash
# 1. 確認 CI 通過（在 feature branch）
# 2. 在 production 目錄以 fast-forward merge 部署
git merge --ff-only feature/<branch_name>
git push origin main

# 3. 部署後確認
git branch --show-current   # main
git log --oneline -1        # 新 SHA
git status --porcelain      # clean
```

## 4. Push 前本地 Lint 規定

**Push 前必須執行以下全部四項，全部通過才可 push。**
工具版本與範圍同 CI（`pyproject.toml` 設定）。

```bash
# 在 worktree 根目錄執行：
isort --check-only src/ dashboard/ tests/ scripts/ config.py
ruff check src/ dashboard/ tests/ scripts/ config.py
black --check src/ dashboard/ tests/ scripts/ config.py
flake8 src/ dashboard/ tests/ scripts/ config.py \
  --max-line-length=88 --extend-ignore=E203,W503,E501 \
  --per-file-ignores="tests/*:E402"
```

**常見 lint 錯誤：**
- `F541`：`f"..."` 中無 `{}`，移除 `f` 前綴
- `F401`：import 未使用，移除
- `black`：執行 `black <file>` 自動修正（格式不改邏輯）
- `isort`：執行 `isort <file>` 自動修正

lint 失敗連續三次退件（2026-12-26 feature/recovery-dec24）。

**合併後 lint 規定（2026-12-29 新增）：**
合併至 main 前，須在本地對合併後結果執行與 CI 相同的 lint；若失敗，建立 `style/xxx` branch
修正並走 CI 全綠後再合併，不得直接 commit main。
（根因：58b754d 在 feature/remove-hardcoded-credentials 合併後，因 black 格式不一致直接 commit main——屬規範違規。）

## 5. 回補驗收標準（量級比較）

**任何回補（recovery / backfill）驗收必須包含：**

1. **相鄰交易日量級比對**：所有欄位的修正後值需與 `±3 個相鄰交易日` 的量級一致，
   計算中位數比值（`target_value / adjacent_median`），比值應落在 `[0.1, 10]` 之間。
2. **全欄位比對**：必須逐欄檢查 `open / high / low / close / volume / amount / change_pct`，
   不得只比對 `close` 或僅做兩個資料庫的互相比對。
3. **量級不一致即報告**：若比值落在 `[0.1, 10]` 範圍外，必須停止寫入、報告問題，
   等待分析確認。

**根因**：2026-12-23 回補（recovery_dec23.py）只比對了 close 與兩資料庫互相比對，
未進行量級比對，導致 volume（1,000×）與 amount（1,000,000×）單位錯誤寫入，
直到 Dec 24/22 量級差異才被發現（2026-12-26）。

## 6. 為何此規範存在

2026-12-25 排程事故：P0-3 feature branch 開發時在 production 目錄執行了
`git checkout -b feature/p03-official-price-source`，導致 16:30 CST 自然排程
在 `feature/p03-official-price-source`（d9374c1）而非 `main`（e490f32）執行。
雖然此次因 `hybrid_shadow_cron_integrated.py` 在兩個分支無差異，實際執行結果不受影響，
但這是不可接受的狀態——任何未審核的分支代碼都可能以 production 身份執行。
