# Check the deployed service and hand its MCP URL and key to the
# Microsoft 365 Copilot agent project.
$ErrorActionPreference = 'Stop'
$url = azd env get-value ADRP_URL
$key = azd env get-value ADRP_SERVE_API_KEY 2>$null
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($key)) {
    $key = (azd env config get infra.parameters.adrpApiKey) -replace '"', ''
}

$status = $null
for ($i = 0; $i -lt 30 -and -not $status; $i++) {
    try {
        $status = Invoke-RestMethod "$url/readiness" -SkipHttpErrorCheck
        if (-not $status.status) { $status = $null; Start-Sleep 5 }
    } catch { Start-Sleep 5 }
}
if (-not $status) { throw "adrp did not answer at $url/readiness" }
if ($status.status -eq 'not_ready') {
    Write-Warning "adrp is running but has no decisions yet: $($status.detail)"
    Write-Warning 'Add the meta-spine to deploy/azure/decisions and run azd deploy.'
}

$body = '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
$list = Invoke-RestMethod "$url/mcp" -Method Post -ContentType 'application/json' -Headers @{ 'x-api-key' = $key } -Body $body
Write-Host "adrp is ready: $url/mcp ($($list.result.tools.Count) tools)"

# The Agents Toolkit reads ordinary settings from .env.dev and only SECRET_*
# values from .env.dev.user.
$agentDir = Join-Path $PSScriptRoot '../../m365-agent/env'
$devEnv = Join-Path $agentDir '.env.dev'
$lines = @(Get-Content $devEnv | Where-Object { $_ -notmatch '^ADRP_MCP_URL=' }) + "ADRP_MCP_URL=$url/mcp"
Set-Content $devEnv $lines
$userEnv = Join-Path $agentDir '.env.dev.user'
$userLines = @()
if (Test-Path $userEnv) { $userLines = @(Get-Content $userEnv | Where-Object { $_ -notmatch '^SECRET_ADRP_MCP_API_KEY=' }) }
Set-Content $userEnv ($userLines + "SECRET_ADRP_MCP_API_KEY=$key")
Write-Host "Set ADRP_MCP_URL in $devEnv and the API key in $userEnv."

$provision = azd env get-value ADRP_PROVISION_M365_AGENT 2>$null
if ($LASTEXITCODE -eq 0 -and $provision -eq 'true') {
    if (-not (Get-Command atk -ErrorAction SilentlyContinue)) {
        throw 'ADRP_PROVISION_M365_AGENT=true but atk is not installed: npm install -g @microsoft/m365agentstoolkit-cli'
    }
    Push-Location (Join-Path $PSScriptRoot '../../m365-agent')
    try { atk provision --env dev --interactive false } finally { Pop-Location }
} else {
    Write-Host 'Next: cd ../m365-agent && atk provision --env dev'
}
