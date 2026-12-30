package com.ma9.host.ui

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Color
import android.net.Uri
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.LinearLayout
import com.ma9.host.overlay.OverlayTheme
import java.io.ByteArrayInputStream

/**
 * Security-hardened local WebView strictly locked to `http://127.0.0.1:<port>/`.
 * Blocks `file://`, `content://`, external hosts, popups, and mixed content.
 */
internal object LocalDashboardWebView {

    private fun isAllowedLoopback(uri: Uri?, allowedPort: Int): Boolean {
        if (uri == null || allowedPort <= 0) return false
        return uri.scheme == "http" && uri.host == "127.0.0.1" && uri.port == allowedPort
    }

    @SuppressLint("SetJavaScriptEnabled")
    fun create(context: Context): WebView =
        object : WebView(context) {
            @Suppress("DEPRECATION")
            override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
                super.onMeasure(widthMeasureSpec, heightMeasureSpec)
                val needed = kotlin.math.ceil(contentHeight * scale.toDouble()).toInt()
                setMeasuredDimension(measuredWidth, maxOf(minimumHeight, needed, measuredHeight))
            }
        }.apply {
            layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT)
            minimumHeight = OverlayTheme.dp(context, 240f)
            setBackgroundColor(Color.TRANSPARENT)
            isVerticalScrollBarEnabled = false
            isNestedScrollingEnabled = false
            // WebView reports contentHeight in CSS px. Re-measure after asynchronous card updates.
            var previous = 0
            viewTreeObserver.addOnPreDrawListener {
                if (contentHeight != previous) {
                    previous = contentHeight
                    post { requestLayout() }
                }
                true
            }
            settings.apply {
                javaScriptEnabled = true
                domStorageEnabled = true
                allowFileAccess = false
                allowContentAccess = false
                @Suppress("DEPRECATION")
                allowFileAccessFromFileURLs = false
                @Suppress("DEPRECATION")
                allowUniversalAccessFromFileURLs = false
                setSupportMultipleWindows(false)
                javaScriptCanOpenWindowsAutomatically = false
                mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
                cacheMode = WebSettings.LOAD_NO_CACHE
            }
        }

    fun bindLoopbackPort(webView: WebView, port: Int, themeMode: String) {
        if (port <= 0) return
        val cleanTheme = when (themeMode) {
            "light", "dark" -> themeMode
            else -> "system"
        }
        webView.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView, url: String) {
                if (!isAllowedLoopback(Uri.parse(url), port)) return
                // The outer ScrollView owns vertical scrolling, including the event timeline.
                view.evaluateJavascript("""
                    document.body.style.minHeight = '0';
                    document.querySelectorAll('.timeline').forEach(el => {
                        el.style.maxHeight = 'none'; el.style.overflowY = 'visible';
                    });
                """.trimIndent()) { view.requestLayout() }
            }

            override fun shouldOverrideUrlLoading(view: WebView?, request: WebResourceRequest?): Boolean {
                return !isAllowedLoopback(request?.url, port)
            }

            override fun shouldInterceptRequest(
                view: WebView?,
                request: WebResourceRequest?,
            ): WebResourceResponse? {
                if (!isAllowedLoopback(request?.url, port)) {
                    return WebResourceResponse(
                        "text/plain",
                        "utf-8",
                        403,
                        "Forbidden",
                        emptyMap(),
                        ByteArrayInputStream(ByteArray(0)),
                    )
                }
                return super.shouldInterceptRequest(view, request)
            }
        }
        webView.loadUrl("http://127.0.0.1:$port/?embed=1&theme=$cleanTheme")
    }

    fun syncTheme(webView: WebView?, themeMode: String) {
        val clean = when (themeMode) {
            "light", "dark" -> themeMode
            else -> "system"
        }
        webView?.evaluateJavascript("window.ma9SetTheme && window.ma9SetTheme('$clean');", null)
    }
}
