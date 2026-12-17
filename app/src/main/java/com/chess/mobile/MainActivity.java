package com.chess.mobile;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.speech.tts.TextToSpeech;
import android.speech.tts.Voice;
import android.view.View;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import androidx.webkit.WebViewAssetLoader;

import java.util.Locale;
import java.util.Set;

public class MainActivity extends Activity implements TextToSpeech.OnInitListener {

    private static final int FILE_CHOOSER_REQ = 1042;

    private WebView webView;
    private TextToSpeech tts;
    private boolean ttsReady = false;
    private long lastBackPress = 0L;
    private ValueCallback<Uri[]> filePathCallback;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        tts = new TextToSpeech(this, this);

        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#262421"));
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);
        webView.setLayerType(View.LAYER_TYPE_HARDWARE, null);
        webView.setVerticalScrollBarEnabled(false);
        webView.setHorizontalScrollBarEnabled(false);
        setContentView(webView);

        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);

        webView.addJavascriptInterface(new CoachBridge(), "AndroidCoach");

        final WebViewAssetLoader assetLoader = new WebViewAssetLoader.Builder()
                .addPathHandler("/assets/", new WebViewAssetLoader.AssetsPathHandler(this))
                .build();

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (filePathCallback != null) {
                    filePathCallback.onReceiveValue(null);
                }
                filePathCallback = callback;
                try {
                    String mime = "*/*";
                    String title = "Выберите файл";
                    if (params != null && params.getAcceptTypes() != null) {
                        for (String t : params.getAcceptTypes()) {
                            if (t != null && t.contains("image")) {
                                mime = "image/*";
                                title = "Выберите фото для аватарки";
                                break;
                            } else if (t != null && t.contains("audio")) {
                                mime = "audio/*";
                                title = "Выберите аудио голоса тренера";
                                break;
                            }
                        }
                    }
                    Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
                    intent.addCategory(Intent.CATEGORY_OPENABLE);
                    intent.setType(mime);
                    startActivityForResult(Intent.createChooser(intent, title), FILE_CHOOSER_REQ);
                    return true;
                } catch (Exception e) {
                    filePathCallback = null;
                    Toast.makeText(MainActivity.this, "Не удалось открыть выбор файла", Toast.LENGTH_SHORT).show();
                    return false;
                }
            }
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
                return assetLoader.shouldInterceptRequest(request.getUrl());
            }
        });

        webView.loadUrl("https://appassets.androidplatform.net/assets/index.html");
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == FILE_CHOOSER_REQ) {
            if (filePathCallback != null) {
                Uri[] results = null;
                if (resultCode == Activity.RESULT_OK && data != null && data.getData() != null) {
                    results = new Uri[]{ data.getData() };
                }
                filePathCallback.onReceiveValue(results);
                filePathCallback = null;
            }
        }
    }

    @Override
    public void onInit(int status) {
        if (status == TextToSpeech.SUCCESS && tts != null) {
            int res = tts.setLanguage(Locale.US);
            if (res != TextToSpeech.LANG_MISSING_DATA && res != TextToSpeech.LANG_NOT_SUPPORTED) {
                applyVoiceProfile("en-US", 0.70f, 0.94f, "m");
                ttsReady = true;
            }
        }
    }

    private void applyVoiceProfile(String langTag, float pitch, float rate, String gender) {
        if (tts == null) return;
        try {
            Locale loc = Locale.forLanguageTag(langTag != null ? langTag : "en-US");
            tts.setLanguage(loc);
            String langPrefix = loc.getLanguage();
            boolean wantFemale = "f".equalsIgnoreCase(gender);

            Set<Voice> voices = tts.getVoices();
            if (voices != null) {
                Voice picked = null;
                for (Voice v : voices) {
                    if (v.isNetworkConnectionRequired()) continue;
                    if (!v.getLocale().getLanguage().equalsIgnoreCase(langPrefix)) continue;
                    String n = v.getName().toLowerCase(Locale.ROOT);
                    if (wantFemale) {
                        if (n.contains("sfg") || n.contains("tpf") || n.contains("iob") || n.contains("female") || n.contains("dfc")) {
                            picked = v; break;
                        }
                    } else {
                        if (n.contains("iom") || n.contains("iol") || n.contains("tpd") || n.contains("male") || n.contains("rjs") || n.contains("dfl")) {
                            picked = v; break;
                        }
                    }
                }
                if (picked != null) {
                    tts.setVoice(picked);
                }
            }
            tts.setPitch(Math.max(0.5f, Math.min(1.5f, pitch)));
            tts.setSpeechRate(Math.max(0.6f, Math.min(1.5f, rate)));
        } catch (Exception ignored) {}
    }

    public class CoachBridge {
        @JavascriptInterface
        public void speak(final String text) {
            speakEx(text, "en-US", 0.70f, 0.94f, "m");
        }

        @JavascriptInterface
        public void speakEx(final String text, final String lang, final float pitch, final float rate, final String gender) {
            if (ttsReady && tts != null && text != null && !text.isEmpty()) {
                runOnUiThread(() -> {
                    try {
                        applyVoiceProfile(lang, pitch, rate, gender);
                        tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "coach_line");
                    } catch (Exception ignored) {}
                });
            }
        }

        @JavascriptInterface
        public void stop() {
            if (tts != null) {
                runOnUiThread(() -> {
                    try { tts.stop(); } catch (Exception ignored) {}
                });
            }
        }

        @JavascriptInterface
        public void openTelegram(final String url) {
            runOnUiThread(() -> {
                try {
                    Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
                    startActivity(intent);
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this, "Не удалось открыть Telegram", Toast.LENGTH_SHORT).show();
                }
            });
        }
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        webView.evaluateJavascript(
                "(function(){return window.onAndroidBack ? window.onAndroidBack() : 0;})()",
                value -> {
                    if ("1".equals(value)) {
                        return;
                    }
                    long now = System.currentTimeMillis();
                    if (now - lastBackPress < 2000) {
                        finish();
                    } else {
                        lastBackPress = now;
                        Toast.makeText(this, "Нажмите «Назад» ещё раз для выхода", Toast.LENGTH_SHORT).show();
                    }
                }
        );
    }

    @Override
    protected void onDestroy() {
        if (tts != null) {
            tts.stop();
            tts.shutdown();
        }
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }
}
