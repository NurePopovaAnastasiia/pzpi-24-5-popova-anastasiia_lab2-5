param(
    [Parameter(Mandatory = $true, Position = 0)]
    [ValidateSet('start', 'stop', 'build-iot', 'iot', 'model', 'test', 'admin', 'backup', 'restore')]
    [string]$Action,
    [string]$PostgresBin = $env:POSTGRES_BIN,
    [string]$TlsDirectory,
    [string]$File,
    [string[]]$AdminArgs
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$state = Join-Path $root '.local'
$cluster = Join-Path $state 'pgdata'
$modelBuild = Join-Path $state 'iot-bin'
$python = Join-Path $state 'venv/Scripts/python.exe'
$passwordFile = Join-Path $state 'db.pass'
$jwtFile = Join-Path $state 'jwt.secret'
$origin = 'https://localhost:8443'
$pgPort = 55432
$pgConnection = @('-h', '127.0.0.1', '-p', "$pgPort", '-U', 'diary')
$utf8 = [Text.UTF8Encoding]::new($false)
$previousEncoding = [Console]::OutputEncoding
$previousEnv = @{}
foreach ($name in 'PATH', 'PYTHONPATH', 'PYTHONUTF8', 'PYTHONDONTWRITEBYTECODE', 'PGPASSWORD', 'DATABASE_URL', 'TEST_DATABASE_URL', 'JWT_SECRET', 'OLLAMA_URL', 'OLLAMA_MODEL') {
    $previousEnv[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

if ($PostgresBin) { $PostgresBin = (Resolve-Path -LiteralPath $PostgresBin).Path }
if ($File) { $File = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($File) }
$tls = if ($TlsDirectory) { (Resolve-Path -LiteralPath $TlsDirectory).Path } else { Join-Path $state 'tls' }
$ca = Join-Path $tls 'ca.pem'

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Command failed: $([IO.Path]::GetFileName($Program)) ($LASTEXITCODE)." }
}

function Get-PgTool($Name) {
    if ($PostgresBin) { return (Join-Path $PostgresBin "$Name.exe") }
    return (Get-Command "$Name.exe" -ErrorAction Stop).Source
}

function Invoke-Pg($Name, [string[]]$Arguments) {
    Invoke-Checked (Get-PgTool $Name) $Arguments
}

function Get-PgStatus {
    & (Get-PgTool pg_ctl) status -D $cluster *> $null
    if ($LASTEXITCODE -notin 0, 3) { throw 'Could not read the local PostgreSQL status.' }
    return $LASTEXITCODE
}

function Initialize-Postgres {
    if (Test-Path -LiteralPath (Join-Path $cluster 'PG_VERSION')) { return }
    New-Item -ItemType Directory -Path $state -Force | Out-Null
    foreach ($secret in $passwordFile, $jwtFile) {
        if (!(Test-Path -LiteralPath $secret)) {
            Invoke-Checked $python @('-c', 'from pathlib import Path; import secrets, sys; Path(sys.argv[1]).open(''x'').write(secrets.token_hex(32))', $secret)
        }
    }
    Invoke-Pg initdb @('-D', $cluster, '--username=diary', '--auth=scram-sha-256', "--pwfile=$passwordFile", '--encoding=UTF8', '--locale=C')
}

function Connect-Postgres {
    if (!(Test-Path -LiteralPath (Join-Path $cluster 'PG_VERSION'))) { throw 'Start the system first.' }
    $env:PGPASSWORD = [IO.File]::ReadAllText($passwordFile).Trim()
    $env:JWT_SECRET = [IO.File]::ReadAllText($jwtFile).Trim()
    $env:DATABASE_URL = "postgresql+psycopg://diary:$($env:PGPASSWORD)@127.0.0.1:$pgPort/diary"
    $directory = Invoke-Pg psql ($pgConnection + @('-X', '-At', '-d', 'postgres', '-v', 'ON_ERROR_STOP=1', '-c', 'SHOW data_directory'))
    if ([IO.Path]::GetFullPath($directory) -ne [IO.Path]::GetFullPath($cluster)) {
        throw 'The PostgreSQL instance does not belong to this project.'
    }
}

function Start-Postgres {
    Initialize-Postgres
    if ((Get-PgStatus) -eq 3) {
        $log = Join-Path $state 'postgres.err.log'
        $pg = Start-Process -FilePath (Get-PgTool postgres) -WindowStyle Hidden -PassThru `
            -ArgumentList @('-D', ('"' + $cluster + '"'), '-h', '127.0.0.1', '-p', "$pgPort") `
            -RedirectStandardOutput (Join-Path $state 'postgres.out.log') -RedirectStandardError $log
        $probe = Get-PgTool pg_isready
        $deadline = [DateTime]::UtcNow.AddSeconds(30)
        do {
            & $probe -q -h 127.0.0.1 -p $pgPort
            if ($LASTEXITCODE -eq 0) { break }
            if ($pg.HasExited -or [DateTime]::UtcNow -ge $deadline) { throw "PostgreSQL did not start. See $log." }
            Start-Sleep -Milliseconds 250
        } while ($true)
    }
    Connect-Postgres
    $exists = Invoke-Pg psql ($pgConnection + @('-X', '-At', '-d', 'postgres', '-v', 'ON_ERROR_STOP=1', '-c', "SELECT 1 FROM pg_database WHERE datname = 'diary'"))
    if ($exists -ne '1') { Invoke-Pg createdb ($pgConnection + @('diary')) }
}

function Build-Iot($Directory, $Target, $Source) {
    New-Item -ItemType Directory -Path $Directory -Force | Out-Null
    Invoke-Checked (Get-Command cl.exe -ErrorAction Stop).Source @(
        '/nologo', '/EHsc', '/std:c++17', '/utf-8', '/W4', '/WX', '/Iiot/include',
        "/Fo$Directory/", "/Fe$Directory/$Target.exe", 'iot/src/device.cpp', $Source
    )
}

Push-Location $root
try {
    [Console]::OutputEncoding = $utf8
    $env:PYTHONUTF8 = '1'
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:PYTHONPATH = Join-Path $root 'iot'
    if ($Action -notin 'build-iot', 'model', 'stop' -and !(Test-Path -LiteralPath $python -PathType Leaf)) {
        throw 'Create the Python environment and install requirements.txt first.'
    }
    if ($Action -in 'admin', 'backup', 'restore', 'test') { Connect-Postgres }

    switch ($Action) {
        'start' {
            Start-Postgres
            if (!$TlsDirectory -and !(Test-Path -LiteralPath $tls)) {
                & (Join-Path $PSScriptRoot 'tls.ps1') -Directory $tls
            }
            if (!$env:OLLAMA_URL) { $env:OLLAMA_URL = 'http://127.0.0.1:11434' }
            if (!$env:OLLAMA_MODEL) { $env:OLLAMA_MODEL = 'qwen2.5:1.5b' }
            Invoke-Checked $python @('-m', 'alembic', 'upgrade', 'head')
            Invoke-Checked $python @('-m', 'alembic', 'check')
            Write-Host "API: $origin; CA: $ca"
            & $python -m uvicorn app.main:app --host 127.0.0.1 --port 8443 --ssl-keyfile (Join-Path $tls 'key.pem') --ssl-certfile (Join-Path $tls 'cert.pem') --no-access-log
            if ($LASTEXITCODE -notin @(0, 130, -1073741510)) { throw "API exited with code $LASTEXITCODE." }
        }
        'stop' {
            if ((Test-Path -LiteralPath (Join-Path $cluster 'PG_VERSION')) -and (Get-PgStatus) -eq 0) {
                Invoke-Pg pg_ctl @('stop', '-D', $cluster, '-m', 'fast', '-w')
            }
        }
        'build-iot' { Build-Iot $modelBuild 'iot-model' 'iot/src/host.cpp' }
        { $_ -in 'iot', 'model' } {
            $model = Join-Path $modelBuild 'iot-model.exe'
            if (!(Test-Path -LiteralPath $model -PathType Leaf)) { throw 'Run build-iot first.' }
            if ($Action -eq 'model') {
                Invoke-Checked $model @((Join-Path $state 'model.cfg'))
            } else {
                $env:PATH = "$modelBuild;$env:PATH"
                Invoke-Checked $python @('-m', 'receiver', '--url', $origin, '--ca', $ca, '--state', $state)
            }
        }
        'test' {
            $runId = [Guid]::NewGuid().ToString('N')
            $testDb = "verify_${runId}_test"
            $testBuild = Join-Path $state "tests/$runId"
            Invoke-Pg createdb ($pgConnection + @($testDb))
            try {
                $env:TEST_DATABASE_URL = $env:DATABASE_URL -replace '/diary$', "/$testDb"
                Build-Iot $testBuild 'iot-model' 'iot/src/host.cpp'
                Build-Iot $testBuild 'iot-core-tests' 'iot/tests/core.cpp'
                $env:PATH = "$testBuild;$env:PATH"
                Invoke-Checked $python @('-m', 'pytest', '-q', '-p', 'no:cacheprovider', 'tests')
                Invoke-Checked (Join-Path $testBuild 'iot-core-tests.exe') @()
                Invoke-Checked $python @('-m', 'unittest', 'discover', '-s', 'iot/tests', '-v')
            }
            finally {
                try { Invoke-Pg dropdb ($pgConnection + @($testDb)) }
                finally {
                    if (Test-Path -LiteralPath $testBuild -PathType Container) {
                        foreach ($artifact in Get-ChildItem -LiteralPath $testBuild -File) {
                            Remove-Item -LiteralPath $artifact.FullName
                        }
                        Remove-Item -LiteralPath $testBuild
                    }
                }
            }
        }
        'admin' { Invoke-Checked $python (@('-m', 'app.admin') + $AdminArgs) }
        'backup' {
            if (!$File -or (Test-Path -LiteralPath $File)) { throw 'Specify a new backup file.' }
            $pending = "$File.$([Guid]::NewGuid().ToString('N')).tmp"
            try {
                Invoke-Pg pg_dump ($pgConnection + @('-d', 'diary', '-Fc', '-f', $pending))
                [IO.File]::Move($pending, $File)
            }
            finally {
                if (Test-Path -LiteralPath $pending -PathType Leaf) { Remove-Item -LiteralPath $pending }
            }
        }
        'restore' {
            if (!$File -or !(Test-Path -LiteralPath $File -PathType Leaf)) { throw 'Backup file not found.' }
            $target = 'restore_' + [Guid]::NewGuid().ToString('N')
            Invoke-Pg createdb ($pgConnection + @($target))
            try {
                Invoke-Pg pg_restore ($pgConnection + @('--single-transaction', '--no-owner', '--no-privileges', '-d', $target, $File))
            }
            catch {
                Invoke-Pg dropdb ($pgConnection + @($target))
                throw
            }
            Write-Host "Restored database: $target"
        }
    }
}
finally {
    Pop-Location
    [Console]::OutputEncoding = $previousEncoding
    foreach ($name in $previousEnv.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previousEnv[$name], 'Process')
    }
}
