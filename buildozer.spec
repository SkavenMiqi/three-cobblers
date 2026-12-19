[app]
title = TalkApp
package.name = talkapp
package.domain = org.skaven
source.dir = .
source.include_exts = py,ttf,ttc,png,jpg,harnessbundle,mathjax
source.include_patterns = assets/mathjax/*.js
source.exclude_dirs = fitness,fitness-original,backups,tests,tools,docs,.git,.venv,.agents
source.exclude_patterns = window-preview.png
version = 1.0.4
icon.filename = assets/brand/icon.png
presplash.filename = assets/brand/presplash.png
presplash.color = #070A0D
requirements = python3,kivy==2.3.1,filetype,pillow,pyjnius,certifi,httpx==0.28.1,httpcore==1.0.9,h11,anyio==4.8.0,sniffio,typing_extensions,idna,soupsieve,beautifulsoup4==4.13.4,pypdf==5.9.0,python-docx==1.1.2,lxml==4.9.3,cryptography,pyjwt==2.15.1,pygments,chardet==5.2.0,schemdraw==0.21
orientation = portrait
fullscreen = 0
android.permissions = INTERNET,RECORD_AUDIO,CAMERA
android.archs = arm64-v8a
android.api = 35
android.minapi = 26
android.enable_androidx = True
android.gradle_dependencies = com.google.zxing:core:3.5.3,com.caverock:androidsvg-aar:1.4
android.add_gradle_repositories = mavenCentral()
android.allow_backup = False
android.accept_sdk_license = True
p4a.branch = v2024.01.21

[buildozer]
log_level = 2
warn_on_root = 1
