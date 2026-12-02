param(
    [string]$HostName,
    [int]$Port,
    [string]$Database,
    [string]$User,
    [string]$Password,
    [switch]$Check
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$settings = Join-Path $projectRoot '.env'
$compose = Join-Path $projectRoot 'docker-compose.yml'
$override = Join-Path $projectRoot '.local/launch.compose.yaml'
$composeArgs = @('compose','--project-directory',$projectRoot,'--env-file',$settings,'-f',$compose)
if (Test-Path -LiteralPath $override) {
    $composeArgs += @('-p','ilfa-panichev-final','-f',$override)
}

$execArgs = @('exec')
$psqlArgs = @()
if ($HostName) { $psqlArgs += @('-h',$HostName) }
if ($Port) { $psqlArgs += @('-p',$Port) }
if ($User) { $psqlArgs += @('-U',$User) }
if ($Database) { $psqlArgs += @('-d',$Database) }
if ($Check) {
    $execArgs += '-T'
    $psqlArgs += @('-v','ON_ERROR_STOP=1','-c','SET search_path=ilfa; SELECT count(*) AS visits, count(DISTINCT patient_id) AS patients, sum(total_visit_sum) AS amount FROM visits;')
}
$previousPassword = $env:PGPASSWORD
try {
    if ($Password) {
        $env:PGPASSWORD = $Password
        $execArgs += @('-e','PGPASSWORD')
    }
    docker @composeArgs @execArgs db sh -c 'exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' sh @psqlArgs
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL connection failed.' }
} finally {
    $env:PGPASSWORD = $previousPassword
}
