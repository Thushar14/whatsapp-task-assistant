' Starts the task assistant in the background with no window (runner.py restarts it if it stops)
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = dir
sh.Run """" & dir & "\venv\Scripts\pythonw.exe"" """ & dir & "\runner.py""", 0, False
