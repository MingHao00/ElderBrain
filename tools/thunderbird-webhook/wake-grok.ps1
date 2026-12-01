#requires -Version 5.1
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'wake-grok-lib.ps1')
$exitCode = Invoke-WakeGrok -ArgumentList @($args)
exit $exitCode
