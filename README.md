Prequitisites to build for windows 
- setup popplar
- setup tesseract
- you need pyinstaller (obviously)

make sure all the paths are correctly configured , make sure by confirming versions and location ( --version and where) 

After this all you gotta do is run pyinstaller --onefile main.py
this produces the exec file in the dist folder
