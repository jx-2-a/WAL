# 叙间 Android 阅读端

安装 JDK 17、Android SDK Platform 36 和 Build Tools 36.0.0。先完成叙间 HTTPS 部署，再从仓库根目录构建。

```powershell
.\android-reader\build.ps1 -SdkRoot 'C:\Android\Sdk' -ServerHost 'your-server.example.ts.net'
```

安装包在 config/android-reader-build/xujian-reader.apk，支持 Android 11 及以上。部署者可以把 APK 放到前端脚本所在目录，安装页便可提供下载。应用使用构建时指定的 HTTPS 主机。网页更新会在应用下次打开时加载。

保管 config/android-reader-build 中的签名证书和密码文件。后续覆盖安装应使用同一签名，发布新版本时递增 AndroidManifest.xml 的 versionCode。
