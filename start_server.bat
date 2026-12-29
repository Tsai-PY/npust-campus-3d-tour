@echo off
chcp 65001 >nul
echo ============================================================
echo   國立屏東科技大學（屏科大 NPUST）3D 立體校園導覽系統
echo   NPUST 3D GIS Campus Tour System (BlenderGIS + DTM 2024)
echo ============================================================
echo.
echo 正在啟動本機網頁伺服器 (http://localhost:8094) ...
start "" http://localhost:8094/index.html
cd /d "%~dp0"
python -m http.server 8094
pause
