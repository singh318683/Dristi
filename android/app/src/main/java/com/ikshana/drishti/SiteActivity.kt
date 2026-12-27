package com.ikshana.drishti

import android.Manifest
import android.annotation.SuppressLint
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.webkit.JavascriptInterface
import android.webkit.PermissionRequest
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.FrameLayout
import android.widget.TextView
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.android.billingclient.api.BillingClient
import com.android.billingclient.api.BillingClientStateListener
import com.android.billingclient.api.BillingFlowParams
import com.android.billingclient.api.BillingResult
import com.android.billingclient.api.PendingPurchasesParams
import com.android.billingclient.api.ProductDetails
import com.android.billingclient.api.Purchase
import com.android.billingclient.api.PurchasesUpdatedListener
import com.android.billingclient.api.QueryProductDetailsParams
import com.android.billingclient.api.QueryPurchasesParams
import org.json.JSONArray
import org.json.JSONObject

/**
 * The Android shell. The site runs in this WebView, and a banner sits under it.
 * Exposes window.DrishtiPlay exactly as the website expects.
 *
 * This class never calls consumeAsync or acknowledgePurchase. The server consumes
 * the token after an Acharya answer starts, which is also how Play is told the
 * purchase was delivered.
 */
class SiteActivity : AppCompatActivity(), PurchasesUpdatedListener {
    private lateinit var web: WebView
    private lateinit var billing: BillingClient
    private var billingReady = false
    private var pendingPurchase: PendingPurchase? = null
    private var banner: BannerAd? = null
    private lateinit var consent: AdsConsent

    // A voice consultation asked for the microphone before Android granted it.
    private var pendingMic: PermissionRequest? = null
    private val askMic = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        val request = pendingMic
        pendingMic = null
        if (request == null) return@registerForActivityResult
        if (granted) request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE)) else request.deny()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        try {
            web = WebView(this)
        } catch (error: Exception) {
            // Some images have no WebView provider. Show the offline screen
            // instead of dying in onCreate.
            android.util.Log.e("Drishti", "WebView unavailable", error)
            startActivity(android.content.Intent(this, OfflineActivity::class.java))
            finish()
            return
        }
        setContentView(R.layout.activity_site)
        findViewById<FrameLayout>(R.id.web_container).addView(
            web,
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT,
            ),
        )
        configureWeb()
        startAds()
        try {
            billing = BillingClient.newBuilder(this)
                .setListener(this)
                .enablePendingPurchases(
                    PendingPurchasesParams.newBuilder().enableOneTimeProducts().build(),
                )
                .build()
            billing.startConnection(object : BillingClientStateListener {
                override fun onBillingSetupFinished(result: BillingResult) {
                    billingReady = result.responseCode == BillingClient.BillingResponseCode.OK
                }

                override fun onBillingServiceDisconnected() {
                    billingReady = false
                }
            })
        } catch (error: Exception) {
            // Play Store is not on every device. The page still loads; purchase
            // resolves as cancelled because billingReady stays false.
            android.util.Log.e("Drishti", "Play Billing unavailable", error)
            billingReady = false
        }
        web.loadUrl(START_URL)
        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                if (web.canGoBack()) web.goBack() else finish()
            }
        })
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureWeb() {
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true
        // The remote voice of a live call plays without an extra tap.
        web.settings.mediaPlaybackRequiresUserGesture = false
        web.webChromeClient = object : WebChromeClient() {
            override fun onPermissionRequest(request: PermissionRequest) {
                runOnUiThread { answerMic(request) }
            }

            override fun onPermissionRequestCanceled(request: PermissionRequest) {
                if (pendingMic == request) pendingMic = null
            }
        }
        web.addJavascriptInterface(Bridge(), "DrishtiPlayNative")
        web.webViewClient = object : WebViewClient() {
            override fun onPageFinished(view: WebView?, url: String?) {
                view?.evaluateJavascript(BRIDGE_JS, null)
            }

            override fun onReceivedError(
                view: WebView?,
                request: WebResourceRequest?,
                error: WebResourceError?,
            ) {
                if (request?.isForMainFrame == true) {
                    startActivity(android.content.Intent(this@SiteActivity, OfflineActivity::class.java))
                    finish()
                }
            }
        }
    }

    /**
     * Only the microphone, and only for the Drishti site. Camera and other
     * resources are always refused. Android's own dialog asks the person first.
     */
    private fun answerMic(request: PermissionRequest) {
        val fromDrishti = request.origin?.host == Uri.parse(ORIGIN).host
        val wantsMic = request.resources.contains(PermissionRequest.RESOURCE_AUDIO_CAPTURE)
        if (!fromDrishti || !wantsMic) {
            request.deny()
            return
        }
        val held = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        if (held) {
            request.grant(arrayOf(PermissionRequest.RESOURCE_AUDIO_CAPTURE))
            return
        }
        pendingMic?.deny()
        pendingMic = request
        askMic.launch(Manifest.permission.RECORD_AUDIO)
    }

    override fun onPurchasesUpdated(result: BillingResult, purchases: MutableList<Purchase>?) {
        val pending = pendingPurchase
        pendingPurchase = null
        if (pending == null) return
        val bought = purchases?.firstOrNull { it.purchaseState == Purchase.PurchaseState.PURCHASED }
        if (result.responseCode == BillingClient.BillingResponseCode.OK && bought != null) {
            finishPurchase(pending.requestId, bought)
            return
        }
        if (result.responseCode == BillingClient.BillingResponseCode.ITEM_ALREADY_OWNED) {
            deliverOwned(pending.requestId, pending.productId)
            return
        }
        // Empty token: the page treats that as a cancelled purchase and does not ask the server.
        finishEmpty(pending.requestId)
    }

    private fun deliverOwned(requestId: String, productId: String) {
        val params = QueryPurchasesParams.newBuilder()
            .setProductType(BillingClient.ProductType.INAPP)
            .build()
        billing.queryPurchasesAsync(params) { _, purchases ->
            val owned = purchases.firstOrNull {
                it.purchaseState == Purchase.PurchaseState.PURCHASED && it.products.contains(productId)
            }
            if (owned != null) finishPurchase(requestId, owned) else finishEmpty(requestId)
        }
    }

    private fun finishPurchase(requestId: String, purchase: Purchase) {
        val body = JSONObject()
            .put("purchaseToken", purchase.purchaseToken)
            .put("productId", purchase.products.firstOrNull() ?: "")
            .put("orderId", purchase.orderId ?: "")
        finishJson(requestId, body)
    }

    private fun finishEmpty(requestId: String) {
        finishJson(requestId, JSONObject().put("purchaseToken", ""))
    }

    private fun finishJson(requestId: String, body: JSONObject) {
        val script = "window.__drishtiPlayFinish(${JSONObject.quote(requestId)}, $body)"
        runOnUiThread { web.evaluateJavascript(script, null) }
    }

    private fun finishList(requestId: String, purchases: List<Purchase>) {
        val rows = JSONArray()
        for (purchase in purchases) {
            if (purchase.purchaseState != Purchase.PurchaseState.PURCHASED) continue
            val productId = purchase.products.firstOrNull() ?: continue
            rows.put(
                JSONObject()
                    .put("itemId", productId)
                    .put("productId", productId)
                    .put("purchaseToken", purchase.purchaseToken),
            )
        }
        val script = "window.__drishtiPlayFinish(${JSONObject.quote(requestId)}, $rows)"
        runOnUiThread { web.evaluateJavascript(script, null) }
    }

    override fun onPause() {
        banner?.pause()
        super.onPause()
    }

    override fun onResume() {
        super.onResume()
        banner?.resume()
    }

    override fun onDestroy() {
        banner?.destroy()
        banner = null
        if (this::billing.isInitialized) billing.endConnection()
        if (this::web.isInitialized) web.destroy()
        super.onDestroy()
    }

    /**
     * Consent is requested before the Ads SDK starts. The banner is anchored
     * under the page, so the site's own tab bar stays tappable.
     */
    private fun startAds() {
        consent = AdsConsent(this)
        val privacy = findViewById<TextView>(R.id.ad_privacy)
        privacy.setOnClickListener {
            consent.showPrivacyOptions(this) { refreshPrivacyButton(privacy) }
        }
        consent.gather(this) {
            if (isFinishing || isDestroyed) return@gather
            refreshPrivacyButton(privacy)
            if (!consent.canRequestAds || banner != null) return@gather
            val container = findViewById<FrameLayout>(R.id.ad_view_container)
            banner = BannerAd(this, container).also { it.start() }
        }
    }

    private fun refreshPrivacyButton(privacy: TextView) {
        privacy.visibility = if (consent.privacyOptionsRequired) android.view.View.VISIBLE else android.view.View.GONE
    }

    private inner class Bridge {
        @JavascriptInterface
        fun beginPurchase(requestId: String, productId: String) {
            runOnUiThread {
                if (!billingReady) {
                    finishEmpty(requestId)
                    return@runOnUiThread
                }
                val product = QueryProductDetailsParams.Product.newBuilder()
                    .setProductId(productId)
                    .setProductType(BillingClient.ProductType.INAPP)
                    .build()
                val query = QueryProductDetailsParams.newBuilder()
                    .setProductList(listOf(product))
                    .build()
                billing.queryProductDetailsAsync(query) { result, details ->
                    runOnUiThread {
                        val item: ProductDetails? = details.productDetailsList?.firstOrNull()
                        if (result.responseCode != BillingClient.BillingResponseCode.OK || item == null) {
                            finishEmpty(requestId)
                            return@runOnUiThread
                        }
                        pendingPurchase = PendingPurchase(requestId, productId)
                        val flow = BillingFlowParams.newBuilder()
                            .setProductDetailsParamsList(
                                listOf(
                                    BillingFlowParams.ProductDetailsParams.newBuilder()
                                        .setProductDetails(item)
                                        .build(),
                                ),
                            )
                            .build()
                        val launched = billing.launchBillingFlow(this@SiteActivity, flow)
                        if (launched.responseCode != BillingClient.BillingResponseCode.OK) {
                            pendingPurchase = null
                            if (launched.responseCode == BillingClient.BillingResponseCode.ITEM_ALREADY_OWNED) {
                                deliverOwned(requestId, productId)
                            } else {
                                finishEmpty(requestId)
                            }
                        }
                    }
                }
            }
        }

        @JavascriptInterface
        fun beginList(requestId: String) {
            runOnUiThread {
                if (!billingReady) {
                    finishList(requestId, emptyList())
                    return@runOnUiThread
                }
                val params = QueryPurchasesParams.newBuilder()
                    .setProductType(BillingClient.ProductType.INAPP)
                    .build()
                billing.queryPurchasesAsync(params) { _, purchases ->
                    finishList(requestId, purchases)
                }
            }
        }
    }

    private data class PendingPurchase(val requestId: String, val productId: String)

    companion object {
        // https://dristi-six.vercel.app/ unless a staging build sets drishtiHost.
        private const val ORIGIN = BuildConfig.SITE_ORIGIN
        // Same mark as the Trusted Web Activity launch URL in AndroidManifest.xml.
        private const val START_URL = ORIGIN + "?shell=android"
        private val BRIDGE_JS = """
            (function () {
              if (window.DrishtiPlay && window.DrishtiPlay.__native) return;
              window.__drishtiPlayWait = window.__drishtiPlayWait || {};
              window.__drishtiPlayFinish = function (id, value) {
                var waiter = window.__drishtiPlayWait[id];
                if (!waiter) return;
                delete window.__drishtiPlayWait[id];
                waiter(value);
              };
              function wait(start) {
                return new Promise(function (resolve) {
                  var id = Math.random().toString(36).slice(2);
                  window.__drishtiPlayWait[id] = resolve;
                  start(id);
                });
              }
              window.DrishtiPlay = {
                __native: true,
                purchase: function (productId) {
                  return wait(function (id) { window.DrishtiPlayNative.beginPurchase(id, String(productId)); });
                },
                listPurchases: function () {
                  return wait(function (id) { window.DrishtiPlayNative.beginList(id); });
                }
              };
            })();
        """.trimIndent()
    }
}
