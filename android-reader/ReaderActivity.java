package org.wal.xujian.reader;

import android.app.Activity;
import android.os.Bundle;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.view.WindowInsets;
import android.view.WindowInsetsController;

public final class ReaderActivity extends Activity {
    private static final String HOST = BuildAddress.HOST;

    @Override
    protected void onCreate(Bundle state) {
        // Reuse the hosted reader and its same-origin project and feedback APIs.
        super.onCreate(state);
        WebView reader = new WebView(this);
        WebSettings settings = reader.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setUserAgentString(settings.getUserAgentString() + " XujianReader/1.0");
        reader.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                // Keep in-app navigation on the configured HTTPS host.
                return !"https".equals(request.getUrl().getScheme())
                    || !HOST.equals(request.getUrl().getHost());
            }
        });
        setContentView(reader);
        reader.loadUrl("https://" + HOST + "/?reader=1");
    }

    @Override
    public void onWindowFocusChanged(boolean focused) {
        // Swiping from a screen edge temporarily reveals Android's system bars.
        super.onWindowFocusChanged(focused);
        if (focused) {
            WindowInsetsController controller = getWindow().getInsetsController();
            if (controller != null) {
                controller.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
                controller.hide(WindowInsets.Type.systemBars());
            }
        }
    }
}
