@echo off
setlocal
pushd "%~dp0.." || exit /b 1
rem Scope the Loop experiment to this process and use the repo's .stitch.json.
set "STITCH_YOLO=loop"
set "STITCH_WORKSPACE="
call npx.cmd --yes --package=@google/stitch@0.14.2 stitch %*
set "stitch_exit=%errorlevel%"
popd
exit /b %stitch_exit%
