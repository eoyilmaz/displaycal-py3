rmdir /s /q dist
%LOCALAPPDATA%\Programs\Python\Python311\python.exe -m pip uninstall -y displaycal
%LOCALAPPDATA%\Programs\Python\Python311\python.exe -m build
for %%w in (dist\displaycal-*.whl) do %LOCALAPPDATA%\Programs\Python\Python311\python.exe -m pip install --upgrade "%%w"
%LOCALAPPDATA%\Programs\Python\Python311\python.exe -m DisplayCAL