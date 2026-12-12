# ============================================================
#  DSH + deepseek-v4.1-flash-1017  故障自检脚本
#  只读，不修改任何配置。可直接复制到其它机器运行。
#
#  用法：
#    powershell -ExecutionPolicy Bypass -File .\dsh-1017-check.ps1
# ============================================================

$ErrorActionPreference = "Continue"

function Write-Head  ($t) { Write-Host ("`n== " + $t + " ==") -ForegroundColor Cyan }
function Write-Ok    ($t) { Write-Host ("  [OK]   " + $t) -ForegroundColor Green }
function Write-Note  ($t) { Write-Host ("  [注意] " + $t) -ForegroundColor Yellow }
function Write-Problem($t){ Write-Host ("  [问题] " + $t) -ForegroundColor Red }
function Write-Info  ($t) { Write-Host ("         " + $t) -ForegroundColor Gray }

$dshHome    = if ($env:DSH_HOME) { $env:DSH_HOME } else { Join-Path $env:USERPROFILE ".dsh" }
$profileDir = if ($env:DSH_PROFILE_DIR) { $env:DSH_PROFILE_DIR } else { Join-Path $dshHome "profiles\desktop" }
$patch      = Join-Path $profileDir "cordis.patch.yml"
$usage      = Join-Path $env:USERPROFILE ".config\magpie\usage.jsonl"

Write-Host "DSH 1017 故障自检" -ForegroundColor White
Write-Info ("DSH_HOME    = " + $dshHome)
Write-Info ("PROFILE_DIR = " + $profileDir)

$findings = @()

# ------------------------------------------------------------
Write-Head "1. 默认模型与推理档位"
# ------------------------------------------------------------
if (Test-Path $patch) {
    $lines = Get-Content $patch -Encoding UTF8

    # 逐行定位 agent-default-model 块，比正则前瞻更稳
    $inBlock = $false
    $modelVal = $null
    $effVal = $null
    foreach ($ln in $lines) {
        if ($ln -match '^\s*-\s+id:\s*agent-default-model\s*$') { $inBlock = $true; continue }
        if ($inBlock -and $ln -match '^\s*-\s+id:') { break }
        if (-not $inBlock) { continue }
        if ($ln -match '^\s+model:\s*(\S+)\s*$')            { $modelVal = $Matches[1] }
        if ($ln -match '^\s+reasoningEffort:\s*(\w+)\s*$')  { $effVal   = $Matches[1] }
    }

    if ($modelVal) { Write-Info ("model = " + $modelVal) }

    if ($effVal) {
        if ($effVal -eq "max") {
            Write-Problem ("reasoningEffort = max  -> 这是'只调工具不说话'的头号元凶")
            Write-Info    "max 档会把输出预算烧在 reasoning 上，实测只有 37.5% 的轮次有可见文字"
            Write-Info    "修复：改为 high，并开新会话（见文档第 2 节 A）"
            $findings += "reasoningEffort 为 max，建议改 high"
        } else {
            Write-Ok ("reasoningEffort = " + $effVal)
        }
    } else {
        Write-Note "未显式设置 reasoningEffort（走模型默认，可能仍是大预算）"
        $findings += "未显式设置 reasoningEffort"
    }
} else {
    Write-Problem ("找不到 " + $patch)
    $findings += "找不到 cordis.patch.yml"
}

# ------------------------------------------------------------
Write-Head "2. 全局旁白约束 AGENTS.md"
# ------------------------------------------------------------
$cwd = (Get-Location).Path
$agentPaths = @(
    (Join-Path $dshHome "AGENTS.md"),
    (Join-Path $env:USERPROFILE ".agents\AGENTS.md"),
    (Join-Path $cwd "AGENTS.md"),
    (Join-Path $cwd "CLAUDE.md")
)
$anyAgent = $false
foreach ($p in $agentPaths) {
    if (Test-Path $p) {
        $len = (Get-Item $p).Length
        Write-Ok ($p + "  (" + $len + " 字节)")
        $anyAgent = $true
        if ($len -gt 65536) { Write-Note "超过默认 65,536 字节预算，可能被截断" }
    } else {
        Write-Info ("[缺] " + $p)
    }
}
if (-not $anyAgent) {
    Write-Problem "没有任何 AGENTS.md -> 模型完全没被要求'要说话'"
    Write-Info    ("修复：在 " + (Join-Path $dshHome "AGENTS.md") + " 写入旁白约定（见文档第 2 节 B），立即生效")
    $findings += "缺少 AGENTS.md 旁白约束"
}

# ------------------------------------------------------------
Write-Head "3. 工具目录膨胀（每轮都要重发的 schema）"
# ------------------------------------------------------------
$mcpList = @(
    @{ Name = "mcp-devtools"; Tokens = 7175; Note = "32 个工具的 Chrome DevTools" },
    @{ Name = "mcp-browser";  Tokens = 4581; Note = "25 个工具的 Playwright" }
)
$totalSaved = 0
foreach ($g in $mcpList) {
    $hit = $false
    if (Test-Path $patch) {
        $hits = @(Select-String -Path $patch -Pattern $g.Name -SimpleMatch -ErrorAction SilentlyContinue)
        if ($hits.Count -gt 0) { $hit = $true }
    }
    if ($hit) {
        Write-Note ($g.Name + " 已启用 —— " + $g.Note + "，约占 " + $g.Tokens + " tok/轮")
        $totalSaved += $g.Tokens
    } else {
        Write-Ok ($g.Name + " 未启用")
    }
}
if ($totalSaved -gt 0) {
    Write-Info  ("关掉以上 MCP 可省约 " + $totalSaved + " tok/轮（本地唯一能显著降 TPM 的杠杆）")
    $findings += ("MCP 占约 " + $totalSaved + " tok/轮，可按需关闭")
} else {
    Write-Ok "未发现冗余 MCP"
}

# ------------------------------------------------------------
Write-Head "4. 1017 的 429 统计与缓存命中"
# ------------------------------------------------------------
if (Test-Path $usage) {
    $rows = @()
    foreach ($line in Get-Content $usage -Encoding UTF8) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        try {
            $o = $line | ConvertFrom-Json
            if ($o.model -like "*1017*") { $rows += $o }
        } catch { }
    }

    if ($rows.Count -gt 0) {
        $tot  = $rows.Count
        $n429 = @($rows | Where-Object { $_.status -eq 429 }).Count
        $rate = $n429 / [Math]::Max($tot, 1)
        $msg  = "1017 请求 " + $tot + " 次，429 " + $n429 + " 次（" + ("{0:P1}" -f $rate) + "）"
        if ($rate -gt 0.10) {
            Write-Problem $msg
            Write-Info    "撞上游共享 TPM。是并发触发的，不是速率（见文档第 3 节）"
            $findings += ("1017 的 429 率 " + ("{0:P1}" -f $rate) + "，偏高")
        } else {
            Write-Ok $msg
        }

        $ok = @($rows | Where-Object { $null -eq $_.status -or $_.status -eq 200 })
        if ($ok.Count -gt 0) {
            $ti = ($ok | Measure-Object -Property in         -Sum).Sum
            $tc = ($ok | Measure-Object -Property cache_read -Sum).Sum
            $to = ($ok | Measure-Object -Property out        -Sum).Sum
            $sum = $ti + $tc
            if ($sum -gt 0) {
                $hitRate = $tc / $sum
                $hitMsg  = "缓存命中率 " + ("{0:P1}" -f $hitRate)
                if ($hitRate -lt 0.80) { Write-Note ($hitMsg + "（偏低，会推高 TPM；健康值 > 80%）") }
                else                   { Write-Ok $hitMsg }
            }
            Write-Info ("平均 prompt 计费 " + ("{0:N0}" -f ($ti / $ok.Count)) + " tok/次；平均输出 " + ("{0:N0}" -f ($to / $ok.Count)) + " tok/次")
        }

        $effGroups = $ok | Group-Object -Property effort
        if ($effGroups) {
            $parts = @()
            foreach ($eg in $effGroups) {
                $nm = if ([string]::IsNullOrEmpty($eg.Name)) { "(未设置)" } else { $eg.Name }
                $parts += ($nm + "=" + $eg.Count)
            }
            Write-Info ("成功请求的 effort 分布：" + ($parts -join ", "))
        }
    } else {
        Write-Info "usage.jsonl 里还没有 1017 的记录"
    }
} else {
    Write-Info ("找不到 " + $usage + "（可能不是 magpie 路线）")
}

# ------------------------------------------------------------
Write-Head "5. 网关连通性（可选，会自动跳过）"
# ------------------------------------------------------------
try {
    $probe = Invoke-WebRequest -Uri "http://127.0.0.1:3425/v1/models" -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop
    Write-Ok ("magpie 网关在 127.0.0.1:3425 上响应（HTTP " + $probe.StatusCode + "）")
} catch {
    Write-Info "magpie 网关未响应或未运行（不影响前 4 项判断）"
}

# ------------------------------------------------------------
Write-Head "汇总"
# ------------------------------------------------------------
if ($findings.Count -eq 0) {
    Write-Host "  未发现问题。若仍有症状，请检查 UI 里手动选择的模型档位是否覆盖了 patch。" -ForegroundColor Green
} else {
    Write-Host ("  发现 " + $findings.Count + " 项可改进点：") -ForegroundColor Yellow
    for ($i = 0; $i -lt $findings.Count; $i++) {
        Write-Host ("    " + ($i + 1) + ". " + $findings[$i]) -ForegroundColor Yellow
    }
    Write-Host "`n  完整修复步骤见：docs\DSH-1017-故障修复指南.md" -ForegroundColor Cyan
}
Write-Host ""
