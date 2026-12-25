# Builds

Carpeta local para los ejecutables de Windows. Los binarios no se versionan; se publican como assets de la release.

- `PDFShrink\PDFShrink.exe`: interfaz en ventana de escritorio, sin consola (distribución recomendada).
- `PDFShrink\PDFShrink-cli.exe`: misma carpeta, para usar desde la terminal.
- `PDFShrink-portable.zip`: la carpeta anterior comprimida.
- `PDFShrink.exe`: ejecutable portable en un solo archivo (solo interfaz).

Para regenerarlos: `build_exe.bat` o `build_exe.bat unarchivo`.
