#requires -Version 5.1
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'wake-grok-lib.ps1')

$script:Failed = New-Object System.Collections.Generic.List[string]

function Assert-True {
  param([string]$Name, [bool]$Condition)
  if (-not $Condition) { $script:Failed.Add($Name) | Out-Null }
}

function New-TempDirectory {
  $path = Join-Path ([System.IO.Path]::GetTempPath()) ([System.IO.Path]::GetRandomFileName())
  New-Item -ItemType Directory -Path $path | Out-Null
  return $path
}

function Write-TempConfig {
  param(
    [string]$Directory,
    [string]$PostTo,
    [string]$Token,
    [int]$Window = 60
  )
  $path = Join-Path $Directory 'config.json'
  $payload = @{
    postTo = $PostTo
    bearerToken = $Token
    coalesceSeconds = $Window
  }
  $json = $payload | ConvertTo-Json -Compress
  $utf8 = New-Object System.Text.UTF8Encoding $false
  [System.IO.File]::WriteAllText($path, $json, $utf8)
  return $path
}

function New-OkSender {
  param($Box)
  $sender = {
    param($Url, $Token, $BodyBytes)
    $Box.Calls += 1
    $Box.Body = [System.Text.Encoding]::UTF8.GetString($BodyBytes)
    $Box.Token = $Token
    return @{ Status = 200; Body = '{"ok":true}' }
  }
  return $sender.GetNewClosure()
}

function Test-PayloadAndArguments {
  $json = New-WebhookJson -Account '工作' -Folder '收件箱' -From '张三 <a@example.com>' `
    -Subject '中文主题'
  $parsed = $json | ConvertFrom-Json
  Assert-True 'payload source' ($parsed.source -eq 'thunderbird')
  Assert-True 'payload account' ($parsed.account -eq '工作')
  Assert-True 'payload folder' ($parsed.folder -eq '收件箱')
  Assert-True 'payload from' ($parsed.from -eq '张三 <a@example.com>')
  Assert-True 'payload subject' ($parsed.subject -eq '中文主题')
  $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
  $roundTrip = [System.Text.Encoding]::UTF8.GetString($bytes)
  Assert-True 'utf8 subject bytes' ($roundTrip.Contains('中文主题'))

  $empty = (New-WebhookJson -Account '' -Folder ' ' -From '' -Subject '') | ConvertFrom-Json
  Assert-True 'empty mail fields omitted' (
    $empty.source -eq 'thunderbird' -and -not $empty.PSObject.Properties['subject']
  )

  $quoted = New-WebhookJson -Subject 'say "hi" \ 主题' | ConvertFrom-Json
  Assert-True 'json escapes quotes' ($quoted.subject -eq 'say "hi" \ 主题')

  $long = '主' * 600
  $limited = (New-WebhookJson -Subject $long) | ConvertFrom-Json
  Assert-True 'subject capped' ($limited.subject.Length -eq 500)

  $args = Get-MailArguments -ArgumentList @(
    '--folder', 'Inbox', '--from', '张三', '--subject', '中文,主题',
    '--force', '--config', 'C:\cfg\config.json', '--unknown', 'x'
  )
  Assert-True 'parse folder' ($args.Folder -eq 'Inbox')
  Assert-True 'parse from' ($args.From -eq '张三')
  Assert-True 'parse subject comma' ($args.Subject -eq '中文,主题')
  Assert-True 'parse force' ($args.Force -eq $true)
  Assert-True 'parse config' ($args.ConfigPath -eq 'C:\cfg\config.json')
  $missing = Get-MailArguments -ArgumentList @('--account', '--subject')
  Assert-True 'flag without value' ($missing.Account -eq '' -and $missing.Subject -eq '')
}

function Test-CoalesceDecision {
  $first = Get-CoalesceDecision -LastPostUnix 0 -Suppressed 0 -NowUnix 1000 `
    -WindowSeconds 60 -Force $false
  Assert-True 'first posts' ($first.Post -eq $true)
  $second = Get-CoalesceDecision -LastPostUnix $first.LastPostUnix -Suppressed 0 `
    -NowUnix 1030 -WindowSeconds 60 -Force $false
  Assert-True 'inside window skips' ($second.Post -eq $false -and $second.Suppressed -eq 1)
  $third = Get-CoalesceDecision -LastPostUnix $first.LastPostUnix -Suppressed 1 `
    -NowUnix 1060 -WindowSeconds 60 -Force $false
  Assert-True 'window end posts' ($third.Post -eq $true)
  $forced = Get-CoalesceDecision -LastPostUnix 1000 -Suppressed 2 -NowUnix 1010 `
    -WindowSeconds 60 -Force $true
  Assert-True 'force posts' ($forced.Post -eq $true)
  $zero = Get-CoalesceDecision -LastPostUnix 1000 -Suppressed 0 -NowUnix 1001 `
    -WindowSeconds 0 -Force $false
  Assert-True 'zero window posts' ($zero.Post -eq $true)
}

function Test-LogRedaction {
  $secret = 'unit-test-token'
  $raw = "see $secret Bearer $secret Authorization: Bearer $secret https://hooks.example/hook?token=$secret"
  $safe = Protect-LogText -Text $raw -Secret $secret
  Assert-True 'log hides secret' (-not $safe.Contains($secret))
  Assert-True 'log hides bearer' (-not $safe.ToLower().Contains('bearer unit'))
  Assert-True 'log strips query' (-not $safe.Contains('?'))
  $long = 'x' * 400
  $cut = Protect-LogText -Text $long -Secret ''
  Assert-True 'log excerpt cap' ($cut.Length -le 180)
}

function Test-ConfigFile {
  $dir = New-TempDirectory
  try {
    $missing = Read-WebhookConfig -Path (Join-Path $dir 'missing.json')
    Assert-True 'missing config' (-not $missing.Ok -and $missing.Error.Contains('找不到配置文件'))

    $example = Join-Path $PSScriptRoot 'config.example.json'
    $exampleText = [System.IO.File]::ReadAllText($example, [System.Text.Encoding]::UTF8)
    $exampleParsed = $exampleText | ConvertFrom-Json
    Assert-True 'example placeholder' ($exampleParsed.bearerToken -eq 'REPLACE_WITH_YOUR_SECRET')
    Assert-True 'example window' ([int]$exampleParsed.coalesceSeconds -eq 60)
    $copied = Join-Path $dir 'config.json'
    [System.IO.File]::WriteAllText($copied, $exampleText, (New-Object System.Text.UTF8Encoding $false))
    $rejected = Read-WebhookConfig -Path $copied
    Assert-True 'placeholder rejected' (-not $rejected.Ok)
    Assert-True 'placeholder error hides token' (-not $rejected.Error.Contains('sk-'))

    $badUrl = Write-TempConfig -Directory $dir -PostTo 'file:///C:/secret' -Token 'real-looking'
    $bad = Read-WebhookConfig -Path $badUrl
    Assert-True 'rejects non http' (-not $bad.Ok)

    $goodPath = Write-TempConfig -Directory $dir -PostTo 'https://hooks.example/hook' `
      -Token 'unit-test-token' -Window 15
    $good = Read-WebhookConfig -Path $goodPath
    Assert-True 'config loads' ($good.Ok -and $good.CoalesceSeconds -eq 15)
    Assert-True 'default config outside repo' (
      (Get-DefaultConfigPath).Contains('\ElderBrain\thunderbird-webhook\config.json')
    )
  } finally {
    Remove-Item -LiteralPath $dir -Recurse -Force
  }
}

function Test-CoalescedPost {
  $dir = New-TempDirectory
  $token = 'unit-test-token'
  try {
    $configPath = Write-TempConfig -Directory $dir -PostTo 'https://hooks.example/hook' `
      -Token $token -Window 60
    $box = @{ Calls = 0; Body = ''; Token = '' }
    $send = New-OkSender -Box $box
    $mutex = 'Local\ElderBrainWakeTest' + [guid]::NewGuid().ToString('N')
    $pause = { }
    $first = Invoke-WakeGrok -ArgumentList @(
      '--config', $configPath, '--from', '张三', '--subject', '中文主题'
    ) -Send $send -Pause $pause -NowUnix 2000 -MutexName $mutex
    $second = Invoke-WakeGrok -ArgumentList @(
      '--config', $configPath, '--subject', '第二封'
    ) -Send $send -Pause $pause -NowUnix 2020 -MutexName $mutex
    Assert-True 'first exit' ($first -eq 0)
    Assert-True 'second exit' ($second -eq 0)
    Assert-True 'one post inside window' ($box.Calls -eq 1)
    $posted = $box.Body | ConvertFrom-Json
    Assert-True 'posted subject' ($posted.subject -eq '中文主题')
    Assert-True 'sender saw token only in memory' ($box.Token -eq $token)
    $log = [System.IO.File]::ReadAllText((Join-Path $dir 'wake.log'), [System.Text.Encoding]::UTF8)
    Assert-True 'log has 200' ($log.Contains('POST 200'))
    Assert-True 'log has coalesced' ($log.Contains('coalesced skip'))
    Assert-True 'log omits token' (-not $log.Contains($token))
    Assert-True 'log omits authorization' (-not $log.ToLower().Contains('authorization'))
  } finally {
    Remove-Item -LiteralPath $dir -Recurse -Force
  }
}

function Test-RetryOnce {
  $dir = New-TempDirectory
  $token = 'unit-test-token'
  try {
    $configPath = Write-TempConfig -Directory $dir -PostTo 'https://hooks.example/hook' `
      -Token $token -Window 0
    $box = @{ Calls = 0 }
    $send = {
      param($Url, $Token, $BodyBytes)
      $Box.Calls += 1
      if ($Box.Calls -eq 1) { return @{ Status = 503; Body = "down $Token" } }
      return @{ Status = 200; Body = 'ok' }
    }.GetNewClosure()
    $mutex = 'Local\ElderBrainWakeRetry' + [guid]::NewGuid().ToString('N')
    $code = Invoke-WakeGrok -ArgumentList @('--config', $configPath, '--force') `
      -Send $send -Pause { } -NowUnix 3000 -MutexName $mutex
    Assert-True 'retry then 200' ($code -eq 0 -and $box.Calls -eq 2)
    $log = [System.IO.File]::ReadAllText((Join-Path $dir 'wake.log'), [System.Text.Encoding]::UTF8)
    Assert-True 'retry log status' ($log.Contains('POST 503'))
    Assert-True 'retry log hides token' (-not $log.Contains($token))

    $failBox = @{ Calls = 0 }
    $failSend = {
      param($Url, $Token, $BodyBytes)
      $failBox.Calls += 1
      throw "socket $Token"
    }.GetNewClosure()
    $failCode = Invoke-WakeGrok -ArgumentList @('--config', $configPath, '--force') `
      -Send $failSend -Pause { } -NowUnix 4000 -MutexName $mutex
    Assert-True 'transport retries once' ($failCode -eq 1 -and $failBox.Calls -eq 2)
    $logAfter = [System.IO.File]::ReadAllText((Join-Path $dir 'wake.log'), [System.Text.Encoding]::UTF8)
    Assert-True 'transport log hides token' (-not $logAfter.Contains($token))
    Assert-True 'transport failed status' ($logAfter.Contains('POST failed status=0 attempts=2'))
  } finally {
    Remove-Item -LiteralPath $dir -Recurse -Force
  }
}

function Get-FreeTcpPort {
  $tcp = New-Object System.Net.Sockets.TcpListener ([System.Net.IPAddress]::Loopback, 0)
  $tcp.Start()
  $port = ([System.Net.IPEndPoint]$tcp.LocalEndpoint).Port
  $tcp.Stop()
  return $port
}

function Start-OneShotListener {
  param([int]$Port)
  $listener = New-Object System.Net.HttpListener
  $listener.Prefixes.Add("http://127.0.0.1:$Port/")
  $listener.Start()
  $box = [hashtable]::Synchronized(@{
    Method = ''
    ContentType = ''
    Authorization = ''
    Body = ''
    Error = ''
  })
  $runspace = [runspacefactory]::CreateRunspace()
  $runspace.Open()
  $powershell = [powershell]::Create()
  $powershell.Runspace = $runspace
  $script = {
    param($Listener, $Box)
    try {
      $context = $Listener.GetContext()
      $Box.Method = $context.Request.HttpMethod
      $Box.ContentType = [string]$context.Request.ContentType
      $Box.Authorization = [string]$context.Request.Headers['Authorization']
      $reader = New-Object System.IO.StreamReader(
        $context.Request.InputStream, [System.Text.Encoding]::UTF8)
      $Box.Body = $reader.ReadToEnd()
      $reader.Close()
      $payload = [System.Text.Encoding]::UTF8.GetBytes('{"ok":true}')
      $context.Response.StatusCode = 200
      $context.Response.ContentType = 'application/json'
      $context.Response.ContentLength64 = $payload.Length
      $context.Response.OutputStream.Write($payload, 0, $payload.Length)
      $context.Response.OutputStream.Close()
    } catch {
      $Box.Error = $_.Exception.Message
    }
  }
  $null = $powershell.AddScript($script).AddArgument($listener).AddArgument($box)
  $handle = $powershell.BeginInvoke()
  return @{
    Listener = $listener
    PowerShell = $powershell
    Handle = $handle
    Box = $box
  }
}

function Stop-OneShotListener {
  param($Session)
  try { $Session.Listener.Stop() } catch { }
  try { $Session.PowerShell.EndInvoke($Session.Handle) | Out-Null } catch { }
  $Session.PowerShell.Dispose()
  $Session.Listener.Close()
}

function Test-HttpRoundTrip {
  $dir = New-TempDirectory
  $token = 'unit-test-token'
  $session = $null
  try {
    $port = Get-FreeTcpPort
    $session = Start-OneShotListener -Port $port
    $url = "http://127.0.0.1:$port/grok"
    $configPath = Write-TempConfig -Directory $dir -PostTo $url -Token $token -Window 60
    $mutex = 'Local\ElderBrainWakeHttp' + [guid]::NewGuid().ToString('N')
    $code = Invoke-WakeGrok -ArgumentList @(
      '--config', $configPath, '--force', '--folder', '收件箱', '--subject', '中文主题'
    ) -Pause { } -NowUnix 5000 -MutexName $mutex
    $done = $session.Handle.AsyncWaitHandle.WaitOne(5000)
    Assert-True 'listener finished' $done
    Assert-True 'http exit' ($code -eq 0)
    Assert-True 'http method' ($session.Box.Method -eq 'POST')
    Assert-True 'http content type' ($session.Box.ContentType -eq 'application/json')
    $expectedAuth = 'Bearer ' + $token
    Assert-True 'http authorization' ($session.Box.Authorization -eq $expectedAuth)
    $body = $session.Box.Body | ConvertFrom-Json
    Assert-True 'http subject' ($body.subject -eq '中文主题')
    Assert-True 'http folder' ($body.folder -eq '收件箱')
    $log = [System.IO.File]::ReadAllText((Join-Path $dir 'wake.log'), [System.Text.Encoding]::UTF8)
    Assert-True 'http log hides token' (-not $log.Contains($token))
  } catch {
    $script:Failed.Add('http round trip') | Out-Null
  } finally {
    if ($session) { Stop-OneShotListener -Session $session }
    if (Test-Path -LiteralPath $dir) {
      Remove-Item -LiteralPath $dir -Recurse -Force
    }
  }
}

function Test-LauncherAndSource {
  $cmdPath = Join-Path $PSScriptRoot 'wake-grok.cmd'
  $cmd = [System.IO.File]::ReadAllText($cmdPath)
  Assert-True 'cmd has powershell flags' (
    $cmd.Contains('powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File')
  )
  Assert-True 'cmd disables delayed expansion' ($cmd.Contains('DisableDelayedExpansion'))
  $names = @(
    'wake-grok.ps1', 'wake-grok-lib.ps1', 'wake-grok-http.ps1',
    'wake-grok.cmd', 'config.example.json', 'README.md'
  )
  $joined = ($names | ForEach-Object {
    [System.IO.File]::ReadAllText((Join-Path $PSScriptRoot $_))
  }) -join "`n"
  Assert-True 'no mail store path' (-not $joined.Contains('E:\Mail'))
  Assert-True 'no cloud mail path' (-not $joined.Contains('迅雷云盘'))
}

Test-PayloadAndArguments
Test-CoalesceDecision
Test-LogRedaction
Test-ConfigFile
Test-CoalescedPost
Test-RetryOnce
function Test-CmdLaunch {
  $dir = New-TempDirectory
  $token = 'unit-test-token'
  $session = $null
  try {
    $port = Get-FreeTcpPort
    $session = Start-OneShotListener -Port $port
    $configPath = Write-TempConfig -Directory $dir -PostTo "http://127.0.0.1:$port/grok" `
      -Token $token -Window 0
    $cmdPath = Join-Path $PSScriptRoot 'wake-grok.cmd'
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $cmdPath
    $psi.Arguments = '--force --config "' + $configPath + '" --subject "中文主题"'
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $proc = [System.Diagnostics.Process]::Start($psi)
    $stdout = $proc.StandardOutput.ReadToEnd()
    $stderr = $proc.StandardError.ReadToEnd()
    $proc.WaitForExit()
    Assert-True 'cmd exit' ($proc.ExitCode -eq 0)
    Assert-True 'cmd stdout' ($stdout.Contains('webhook accepted 200'))
    $visible = $stdout + $stderr
    Assert-True 'cmd hides token' (-not $visible.Contains($token))
    $done = $session.Handle.AsyncWaitHandle.WaitOne(5000)
    $bodyOk = $done -and $session.Box.Body.Contains('中文主题')
    Assert-True 'cmd posted subject' $bodyOk
    $authOk = $session.Box.Authorization -eq ('Bearer ' + $token)
    Assert-True 'cmd authorization' $authOk
  } catch {
    $script:Failed.Add('cmd launch') | Out-Null
  } finally {
    if ($session) { Stop-OneShotListener -Session $session }
    if (Test-Path -LiteralPath $dir) { Remove-Item -LiteralPath $dir -Recurse -Force }
  }
}

Test-HttpRoundTrip
Test-CmdLaunch
Test-LauncherAndSource

if ($script:Failed.Count -gt 0) {
  Write-Output ('FAILED ' + $script:Failed.Count)
  $script:Failed | ForEach-Object { Write-Output $_ }
  exit 1
}
Write-Output 'ok'
exit 0
