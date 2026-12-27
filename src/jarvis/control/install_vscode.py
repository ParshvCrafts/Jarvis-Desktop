"""`jarvis vscode`: packs the small VS Code extension that ships with the app and installs it. Only when you ask for it.
Windows of VS Code that are already open use it after "Developer: Reload Window"."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

HERE = Path(__file__).parent / "vscode_extension"
FILES = ("package.json", "extension.js", "text.js")


def pack(to: Path) -> Path:
    """A .vsix is a zip with two small lists in front."""
    m = json.loads((HERE / "package.json").read_text(encoding="utf-8"))
    vsix = to / f"{m['name']}-{m['version']}.vsix"
    manifest = f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
<Metadata><Identity Language="en-US" Id={quoteattr(m['name'])} Version={quoteattr(m['version'])}
 Publisher={quoteattr(m['publisher'])}/>
<DisplayName>{escape(m['displayName'])}</DisplayName><Description>{escape(m['description'])}</Description>
<Properties><Property Id="Microsoft.VisualStudio.Code.Engine" Value={quoteattr(m['engines']['vscode'])}/>
<Property Id="Microsoft.VisualStudio.Code.ExtensionKind" Value="ui"/></Properties></Metadata>
<Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation><Dependencies/>
<Assets><Asset Type="Microsoft.VisualStudio.Code.Manifest"
 Path="extension/package.json" Addressable="true"/></Assets>
</PackageManifest>"""
    types = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="json" ContentType="application/json"/>
<Default Extension="js" ContentType="application/javascript"/>
<Default Extension="vsixmanifest" ContentType="text/xml"/></Types>"""
    with zipfile.ZipFile(vsix, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("extension.vsixmanifest", manifest)
        z.writestr("[Content_Types].xml", types)
        for f in FILES:
            z.write(HERE / f, f"extension/{f}")
    return vsix


def main(remove: bool = False) -> int:
    exe = shutil.which("code.cmd") or shutil.which("code")
    if exe is None:
        print("VS Code's `code` command was not found. In VS Code press Ctrl+Shift+P and choose "
              "\"Shell Command: Install 'code'\", or install VS Code again with \"Add to PATH\" ticked.")
        return 1
    if remove:
        m = json.loads((HERE / "package.json").read_text(encoding="utf-8"))
        return subprocess.run([exe, "--uninstall-extension", f"{m['publisher']}.{m['name']}"]).returncode
    with tempfile.TemporaryDirectory() as tmp:
        return subprocess.run([exe, "--install-extension", str(pack(Path(tmp))), "--force"]).returncode
