package com.chess.mobile;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import androidx.webkit.WebViewAssetLoader;
import java.util.HashMap;
import java.util.Map;

public class MainActivity extends Activity {
    private WebView webView;
    private ValueCallback<Uri[]> filePathCallback;
    private static final int FILE_CHOOSER_REQ = 1001;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setStatusBarColor(Color.parseColor("#262421"));
        getWindow().setNavigationBarColor(Color.parseColor("#211f1c"));

        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#302e2b"));
        setContentView(webView);

        WebSettings s = webView.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setAllowFileAccess(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);

        final WebViewAssetLoader assetLoader = new WebViewAssetLoader.Builder()
                .addPathHandler("/assets/", new WebViewAssetLoader.AssetsPathHandler(this))
                .build();

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                WebResourceResponse resp = assetLoader.shouldInterceptRequest(uri);
                if (resp != null) {
                    String path = uri.getPath();
                    if (path != null) {
                        String lower = path.toLowerCase();
                        if (lower.endsWith(".m4a") || lower.endsWith(".mp4")) {
                            resp.setMimeType("audio/mp4");
                        } else if (lower.endsWith(".mp3")) {
                            resp.setMimeType("audio/mpeg");
                        } else if (lower.endsWith(".wav")) {
                            resp.setMimeType("audio/wav");
                        } else if (lower.endsWith(".svg")) {
                            resp.setMimeType("image/svg+xml");
                        } else if (lower.endsWith(".js")) {
                            resp.setMimeType("application/javascript");
                        } else if (lower.endsWith(".css")) {
                            resp.setMimeType("text/css");
                        } else if (lower.endsWith(".html")) {
                            resp.setMimeType("text/html");
                        }
                    }
                    Map<String, String> headers = new HashMap<>();
                    if (resp.getResponseHeaders() != null) {
                        headers.putAll(resp.getResponseHeaders());
                    }
                    headers.put("Access-Control-Allow-Origin", "*");
                    resp.setResponseHeaders(headers);
                }
                return resp;
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String scheme = uri.getScheme();
                if (scheme != null && (scheme.equals("tg")
                        || uri.toString().startsWith("https://t.me/")
                        || uri.toString().startsWith("http://t.me/"))) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, uri));
                        return true;
                    } catch (Exception ignored) {}
                }
                return false;
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> cb, FileChooserParams params) {
                if (filePathCallback != null) filePathCallback.onReceiveValue(null);
                filePathCallback = cb;
                try {
                    startActivityForResult(params.createIntent(), FILE_CHOOSER_REQ);
                    return true;
                } catch (Exception e) {
                    filePathCallback = null;
                    return false;
                }
            }
        });

        webView.loadUrl("https://appassets.androidplatform.net/assets/index.html");
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode == FILE_CHOOSER_REQ && filePathCallback != null) {
            Uri[] results = WebChromeClient.FileChooserParams.parseResult(resultCode, data);
            filePathCallback.onReceiveValue(results);
            filePathCallback = null;
            return;
        }
        super.onActivityResult(requestCode, resultCode, data);
    }

    @Override
    public void onBackPressed() {
        if (webView != null) {
            webView.evaluateJavascript("(function(){return window.onAndroidBack ? window.onAndroidBack() : 0;})()", val -> {
                if (!"1".equals(val) && !"true".equals(val)) {
                    runOnUiThread(() -> MainActivity.super.onBackPressed());
                }
            });
        } else {
            super.onBackPressed();
        }
    }
}
