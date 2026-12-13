package com.bilimcp.app

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.View
import android.webkit.JavascriptInterface
import android.webkit.CookieManager
import android.webkit.PermissionRequest
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.ProgressBar
import android.widget.TextView
import org.json.JSONObject
import java.io.File

class MainActivity : Activity() {
    private lateinit var webView: WebView
    private lateinit var progress: ProgressBar
    private lateinit var hint: TextView
    private lateinit var loading: View
    private val handler = Handler(Looper.getMainLooper())
    private var loaded = false
    private var attempts = 0

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        webView = findViewById(R.id.webView)
        progress = findViewById(R.id.progress)
        hint = findViewById(R.id.hint)
        loading = findViewById(R.id.loading)

        if (Build.VERSION.SDK_INT >= 33) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
        }

        webView.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            databaseEnabled = true
            mediaPlaybackRequiresUserGesture = false
            mixedContentMode = WebSettings.MIXED_CONTENT_ALWAYS_ALLOW
            cacheMode = WebSettings.LOAD_DEFAULT
            allowFileAccess = false
            userAgentString = userAgentString.replace("; wv", "")
        }
        webView.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView?, url: String?) {
                loaded = true
                loading.visibility = View.GONE
                progress.visibility = View.GONE
                hint.visibility = View.GONE
            }

            override fun onReceivedError(
                view: WebView?,
                request: WebResourceRequest?,
                error: WebResourceError?
            ) {
                if (request?.isForMainFrame == true) {
                    loaded = false
                    retry()
                }
            }
        }
        webView.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest?) {
                request?.grant(request.resources)
            }
        }
        webView.addJavascriptInterface(Bridge(), "AndroidBridge")
        CookieManager.getInstance().setAcceptCookie(true)
        CookieManager.getInstance().setAcceptThirdPartyCookies(webView, true)

        startServer()
        handler.postDelayed({ load() }, 900)
    }

    private fun startServer() {
        val intent = Intent(this, ServerService::class.java)
        if (Build.VERSION.SDK_INT >= 26) {
            startForegroundService(intent)
        } else {
            startService(intent)
        }
    }

    private fun serverPort(): Int {
        return try {
            val file = File(filesDir, "settings.json")
            if (!file.exists()) return 8765
            JSONObject(file.readText()).optJSONObject("mcp")?.optInt("port", 8765) ?: 8765
        } catch (_: Exception) {
            8765
        }
    }

    private fun load() {
        if (isFinishing) return
        loaded = false
        attempts = 0
        loading.visibility = View.VISIBLE
        progress.visibility = View.VISIBLE
        hint.visibility = View.VISIBLE
        hint.text = "正在启动 AI 服务…"
        webView.loadUrl("http://127.0.0.1:${serverPort()}/")
    }

    private fun retry() {
        if (loaded || isFinishing) return
        if (attempts++ > 25) {
            hint.text = "本地服务启动失败，请重新打开应用"
            hint.visibility = View.VISIBLE
            progress.visibility = View.GONE
            return
        }
        hint.text = "正在启动 AI 服务…"
        loading.visibility = View.VISIBLE
        hint.visibility = View.VISIBLE
        progress.visibility = View.VISIBLE
        handler.postDelayed({
            if (!loaded && !isFinishing) {
                webView.loadUrl("http://127.0.0.1:${serverPort()}/")
            }
        }, 900)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (!this::webView.isInitialized) {
            finish()
            return
        }
        webView.evaluateJavascript(
            "window.handleAndroidBack ? window.handleAndroidBack() : false"
        ) { result ->
            if (result == "false" || result == "null") {
                finish()
            }
        }
    }

    inner class Bridge {
        @JavascriptInterface
        fun openUrl(url: String) {
            try {
                startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            } catch (_: Exception) {
            }
        }

        @JavascriptInterface
        fun restartServer() {
            handler.post {
                stopService(Intent(this@MainActivity, ServerService::class.java))
                handler.postDelayed({
                    startServer()
                    load()
                }, 700)
            }
        }

        @JavascriptInterface
        fun version(): String = "0.3.0"
    }
}
