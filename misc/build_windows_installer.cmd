rmdir /s /q dist
%LOCALAPPDATA%\Programs\Python\Python311\python.exe -m pip uninstall -y displaycal
%LOCALAPPDATA%\Programs\Python\Python311\python.exe -m build
for %%w in (dist\displaycal-*.whl) do %LOCALAPPDATA%\Programs\Python\Python311\python.exe -m pip install --upgrade "%%w"
%LOCALAPPDATA%\Programs\Python\Python311\python.exe _native_build\freeze.py
%LOCALAPPDATA%\Programs\Python\Python311\python.exe native_build.py inno
cd dist
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" DisplayCAL-Setup-py2exe.win-amd64-py3.11.iss
cd ..