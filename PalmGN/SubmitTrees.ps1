param([switch]$CheckOnly, [switch]$GitOnly, [switch]$P4Only)
$ErrorActionPreference = 'Stop'
if ($GitOnly -and $P4Only) { throw 'Choose one destination or omit both flags.' }
$repo = Split-Path -Parent $PSScriptRoot
$commit = '5f0d0cbec1630b4fde63bd7b19690322d65b28b0'
$target = 'https://github.com/aran34x/blender-arantools.git'
$bundle = Join-Path $PSScriptRoot 'AranTrees.bundle'
$trees = 'A:\Unreal Projects\Bird_Simulator\3D\Trees'
$p4User = 'super'
$p4Client = 'UnrealWS_Giuseppe'
$p4flags = @('-p','perforce.acsoftware.it:1666','-u',$p4User,'-c',$p4Client)
$files = [ordered]@{
    'Hero_Area_Trees_PalmGN.blend' = 'C84EDA661E59CAA96D84DA86F71772339063E8A9D2F078F713E557DF9288232B'
    'PalmFiber_Alpha.png' = 'E9DC42DC351C1BA26747AA1FE655F0F1BC9B2D1BFCE311EB4E6614D675AC437B'
    'PalmFiber_Color.png' = '962E62D7C54AB015D658B604B03EB09813FFB4EC1FB74712F41D48171571210E'
    'PalmFiber_NormalGL.png' = '62EFF812671C8EF776442C35107638B59CFCD5676901BCA860F18255BF6C2937'
}
function Invoke-TreePerforce {
    & p4 @p4flags @args
    if ($LASTEXITCODE -ne 0) { throw "Perforce failed on $($args[0])" }
}
$problems = @()
if (!$P4Only) {
    try {
        git -C $repo bundle verify $bundle
        if ($LASTEXITCODE -ne 0) { throw 'Missing Git base commit or invalid bundle' }
        if (!$CheckOnly) {
            git -C $repo fetch --no-tags $bundle refs/heads/main
            if ($LASTEXITCODE -ne 0) { throw 'Git bundle fetch failed' }
            git -C $repo push $target "${commit}:refs/heads/main"
            if ($LASTEXITCODE -ne 0) { throw 'Git push failed' }
            $published = git -C $repo ls-remote $target refs/heads/main
            if ($published -notmatch "^$commit\s") { throw 'Cannot confirm Git push' }
            Write-Output "Published $commit"
        }
    } catch { $problems += $_.Exception.Message }
}
if (!$GitOnly) {
    try {
        $paths = @()
        foreach ($name in $files.Keys) {
            $src = Join-Path $PSScriptRoot $name
            if ((Get-FileHash -LiteralPath $src).Hash -ne $files[$name]) { throw "Source changed: $name" }
            $folder = if ($name.EndsWith('.png')) { Join-Path $trees 'textures' } else { $trees }
            $path = Join-Path $folder $name
            if (Test-Path -LiteralPath $path) { throw "Will not overwrite $path" }
            $paths += $path
        }
        Write-Output $paths
        if (!$CheckOnly) {
            $known = @(Invoke-TreePerforce -ztag -F '%depotFile%' files -e (Join-Path $trees '...'))
            foreach ($path in $paths) {
                $mapping = Invoke-TreePerforce where $path
                if (!$mapping -or $mapping -match '^-//') { throw "Unmapped file: $path" }
                $leaf = Split-Path -Leaf $path
                if ($known -like "*/$leaf") { throw "File already in depot: $path" }
            }
            $form = "Change: new`nClient: $p4Client`nUser: $p4User`nDescription:`n`tAdd editable palm Geometry Nodes scene and 2K fiber alpha, color and normal maps`n"
            $created = $form | & p4 @p4flags change -i
            if ($LASTEXITCODE -ne 0 -or "$created" -notmatch 'Change (\d+) created') { throw "Cannot create changelist: $created" }
            $change = $Matches[1]
            Write-Output "Working in changelist $change"
            foreach ($path in $paths) {
                $name = Split-Path -Leaf $path
                [IO.File]::Copy((Join-Path $PSScriptRoot $name),$path,$false)
                if ((Get-FileHash -LiteralPath $path).Hash -ne $files[$name]) { throw "Copy failed: $path" }
                Invoke-TreePerforce add -c $change $path
            }
            $opened = @(Invoke-TreePerforce opened -c $change)
            if ($opened.Count -ne $files.Count) { throw "Check pending changelist $change" }
            Invoke-TreePerforce submit -c $change
        }
    } catch { $problems += $_.Exception.Message }
}
if ($problems.Count) { throw ($problems -join [Environment]::NewLine) }
