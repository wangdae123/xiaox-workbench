# Capture only the file list in a verified Explorer window, never the desktop.
param([string]$Folder, [long]$WindowId, [int]$Page)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
function Finish($data) {
    [Console]::Write(($data | ConvertTo-Json -Compress -Depth 4))
    exit 0
}
function Fail($code) { Finish @{ error = $code } }
try {
    Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing
    Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class WindowImage {
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr window, IntPtr dc, int flags);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr window);
}
'@
    [void][WindowImage]::SetProcessDPIAware()
    $shell = New-Object -ComObject Shell.Application
    function Matches($entry) {
        try {
            return ([IO.Path]::GetFileName($entry.FullName) -eq 'explorer.exe' -and
                $entry.Document.Folder.Self.Path.TrimEnd('\') -eq $Folder.TrimEnd('\'))
        } catch { return $false }
    }
    function VerifyWindow {
        $found = @($shell.Windows() | Where-Object { $_.HWND -eq $WindowId })
        if ($found.Count -ne 1 -or !(Matches $found[0]) -or
            $found[0].Document.CurrentViewMode -ne 4 -or [WindowImage]::IsIconic([IntPtr]$WindowId)) { Fail 'changed' }
    }
    if (!$WindowId) {
        $old = @($shell.Windows() | ForEach-Object { $_.HWND })
        Start-Process -FilePath (Join-Path $env:WINDIR 'explorer.exe') -ArgumentList ('/n,"' + $Folder + '"')
        for ($i = 0; $i -lt 50; $i++) {
            Start-Sleep -Milliseconds 150
            $entry = $shell.Windows() | Where-Object { $_.HWND -notin $old -and (Matches $_) } | Select-Object -First 1
            if ($entry) { break }
        }
        if (!$entry) { Fail 'window' }
        $WindowId = $entry.HWND
        $entry.Document.CurrentViewMode = 4
        Start-Sleep -Milliseconds 600
    }
    VerifyWindow
    $window = [Windows.Automation.AutomationElement]::FromHandle([IntPtr]$WindowId)
    $condition = New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::AutomationIdProperty, 'ItemsView')
    $lists = @($window.FindAll([Windows.Automation.TreeScope]::Descendants, $condition) | Where-Object { !$_.Current.IsOffscreen })
    if ($lists.Count -ne 1) { Fail 'window' }
    $list = $lists[0]
    $box = $window.Current.BoundingRectangle
    $area = $list.Current.BoundingRectangle
    if (!$box.Contains($area) -or $area.Width -lt 200 -or $area.Height -lt 120 -or
        $box.Width * $box.Height -gt 32000000) { Fail 'window' }
    $rowType = New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::ListItem)
    function VisibleRows {
        $list.FindAll([Windows.Automation.TreeScope]::Children, $rowType) | ForEach-Object {
            $props = $_.Current
            $rect = $props.BoundingRectangle
            if (!$props.IsOffscreen -and $rect.Height -gt 0 -and $rect.Bottom -gt $area.Top -and $rect.Top -lt $area.Bottom) {
                [pscustomobject]@{ Y = $rect.Top; Bottom = $rect.Bottom; Name = $props.Name }
            }
        } | Sort-Object Y
    }
    $doc = ($shell.Windows() | Where-Object { $_.HWND -eq $WindowId } | Select-Object -First 1).Document
    $items = $doc.Folder.Items()
    $count = $items.Count
    $scroll = $null
    if ($list.TryGetCurrentPattern([Windows.Automation.ScrollPattern]::Pattern, [ref]$scroll) -and $scroll.Current.VerticallyScrollable) {
        $scroll.SetScrollPercent(-1, 0)
        Start-Sleep -Milliseconds 250
    }
    $top = @(VisibleRows)
    if ($count -and !$top.Count) { Fail 'scroll' }
    $capacity = [Math]::Max(1, @($top | Where-Object { $_.Bottom -le $area.Bottom }).Count)
    $stride = [Math]::Max(1, $capacity - 2)
    $pages = 1 + [Math]::Ceiling([Math]::Max(0, $count - $capacity) / $stride)
    if ($Page -lt 1 -or $Page -gt $pages) { Fail 'range' }
    if ($Page -gt 1) {
        if (!$scroll -or !$scroll.Current.VerticallyScrollable) { Fail 'scroll' }
        $scroll.SetScrollPercent(-1, [Math]::Min([double]100, 100.0 * ($Page - 1) * $stride / ($count - $capacity)))
        Start-Sleep -Milliseconds 350
    }
    $rows = @(VisibleRows)
    if ($count -and !$rows.Count) { Fail 'scroll' }
    $first = 0
    $names = @()
    if ($count) {
        # Match the displayed rows to the shell view in order. Ambiguous
        # display names cannot safely be used for file selection.
        $start = [Math]::Max(0, [Math]::Min([int](($Page - 1) * $stride), [int]($count - $capacity)) - 4)
        $stop = [Math]::Min([int]($count - $rows.Count), [int]($start + 8))
        for ($i = $start; $i -le $stop; $i++) {
            if ($items.Item($i).Name -cne $rows[0].Name) { continue }
            $candidate = @()
            for ($j = 0; $j -lt $rows.Count; $j++) {
                $item = $items.Item($i + $j)
                if ($item.Name -cne $rows[$j].Name -or [IO.Path]::GetDirectoryName($item.Path) -ne $Folder) { break }
                $candidate += [IO.Path]::GetFileName($item.Path)
            }
            if ($candidate.Count -eq $rows.Count) {
                if ($first) { Fail 'scroll' }
                $first = $i + 1
                $names = $candidate
            }
        }
        if (!$first) { Fail 'scroll' }
    }
    VerifyWindow
    $bitmap = New-Object Drawing.Bitmap([int]$box.Width, [int]$box.Height)
    $g = [Drawing.Graphics]::FromImage($bitmap)
    $dc = $g.GetHdc()
    try { $ok = [WindowImage]::PrintWindow([IntPtr]$WindowId, $dc, 2) }
    finally { $g.ReleaseHdc($dc); $g.Dispose() }
    if (!$ok) { Fail 'capture' }
    VerifyWindow
    $after = @(VisibleRows)
    if ($window.Current.BoundingRectangle -ne $box -or $list.Current.BoundingRectangle -ne $area -or
        $doc.Folder.Items().Count -ne $count -or $after.Count -ne $rows.Count) { Fail 'changed' }
    for ($i = 0; $i -lt $rows.Count; $i++) {
        if ($rows[$i].Name -cne $after[$i].Name -or $rows[$i].Y -ne $after[$i].Y) { Fail 'changed' }
    }
    $crop = New-Object Drawing.Rectangle(($area.X - $box.X), ($area.Y - $box.Y), $area.Width, $area.Height)
    $image = $bitmap.Clone($crop, [Drawing.Imaging.PixelFormat]::Format24bppRgb)
    $stream = New-Object IO.MemoryStream
    $image.Save($stream, [Drawing.Imaging.ImageFormat]::Png)
    Finish @{ window = $WindowId; page = $Page; pages = $pages; count = $count; first = $first
        last = $(if ($count) { $first + $rows.Count - 1 } else { 0 }); names = $names
        png = [Convert]::ToBase64String($stream.ToArray()) }
} catch { Fail 'capture' }
