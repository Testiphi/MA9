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
    fun create(context: Context, heightDp: Float = 720f): WebView =
        WebView(context).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                OverlayTheme.dp(context, heightDp),
            )
            setBackgroundColor(Color.TRANSPARENT)
            isVerticalScrollBarEnabled = true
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
