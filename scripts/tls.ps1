param(
    [string]$Directory = '.local/tls',
    [string]$LanAddress,
    [ValidatePattern('^[A-Za-z0-9 -]+$')][string]$CaName = 'Diary Local CA'
)

$ErrorActionPreference = 'Stop'
$openssl = Get-Command openssl -ErrorAction Stop
$serverDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Directory)
$authorityDir = "$serverDir-authority"
$san = 'DNS:localhost,IP:127.0.0.1'
if ($LanAddress) {
    $ip = [Net.IPAddress]::Parse($LanAddress)
    $san += ",IP:$ip"
}
if ((Test-Path -LiteralPath $serverDir) -or (Test-Path -LiteralPath $authorityDir)) {
    throw 'Choose a new certificate directory.'
}
New-Item -ItemType Directory -Path $serverDir, $authorityDir | Out-Null

function Invoke-OpenSSL {
    & $openssl.Source @args
    if ($LASTEXITCODE -ne 0) { throw "OpenSSL failed, exit code $LASTEXITCODE." }
}

$ca = Join-Path $serverDir 'ca.pem'
$issuer = Join-Path $authorityDir 'ca.key'
$key = Join-Path $serverDir 'key.pem'
$cert = Join-Path $serverDir 'cert.pem'
$csr = Join-Path $authorityDir 'server.csr'
$extensions = Join-Path $authorityDir 'extensions.cnf'
@(
    'basicConstraints=critical,CA:FALSE'
    'keyUsage=critical,digitalSignature,keyEncipherment'
    'extendedKeyUsage=serverAuth'
    "subjectAltName=$san"
) | Set-Content -LiteralPath $extensions -Encoding Ascii
$caArgs = @('req', '-x509', '-newkey', 'rsa:3072', '-sha256', '-nodes', '-days', '180', '-subj', "/CN=$CaName",
    '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0', '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
    '-keyout', $issuer, '-out', $ca)
Invoke-OpenSSL @caArgs
Invoke-OpenSSL req -new -newkey rsa:2048 -sha256 -nodes -subj '/CN=localhost' -keyout $key -out $csr
$serverArgs = @('x509', '-req', '-sha256', '-days', '90', '-in', $csr, '-CA', $ca, '-CAkey', $issuer,
    '-CAserial', (Join-Path $authorityDir 'serial'), '-CAcreateserial', '-extfile', $extensions, '-out', $cert)
Invoke-OpenSSL @serverArgs
Invoke-OpenSSL verify -CAfile $ca -verify_hostname localhost -purpose sslserver $cert
Invoke-OpenSSL x509 -in $ca -noout -fingerprint -sha256
