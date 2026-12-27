package com.ikshana.drishti

import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import com.google.android.gms.ads.AdListener
import com.google.android.gms.ads.AdRequest
import com.google.android.gms.ads.AdSize
import com.google.android.gms.ads.AdView
import com.google.android.gms.ads.LoadAdError
import com.google.android.gms.ads.MobileAds

/**
 * One anchored banner under the WebView. The standard adaptive height is used
 * instead of the large adaptive size, which can grow to 150dp and crowd the chart.
 */
class BannerAd(
    private val activity: SiteActivity,
    private val container: FrameLayout,
) {
    private var adView: AdView? = null
    private var started = false

    fun start() {
        if (started) return
        started = true
        Thread {
            MobileAds.initialize(activity) {}
            activity.runOnUiThread { load() }
        }.start()
    }

    fun pause() {
        adView?.pause()
    }

    fun resume() {
        adView?.resume()
    }

    fun destroy() {
        val view = adView ?: return
        (view.parent as? ViewGroup)?.removeView(view)
        view.destroy()
        adView = null
        container.removeAllViews()
        container.visibility = View.GONE
    }

    private fun load() {
        if (activity.isFinishing || activity.isDestroyed) return
        val widthDp = activity.resources.configuration.screenWidthDp
        // Deprecated in SDK 25 in favour of the large banner. The standard size
        // stays within 15% of the screen height, which leaves the reading visible.
        @Suppress("DEPRECATION")
        val size = AdSize.getCurrentOrientationAnchoredAdaptiveBannerAdSize(activity, widthDp)
        if (size == AdSize.INVALID) return

        val view = AdView(activity)
        view.adUnitId = AdIds.bannerUnitId(activity)
        view.setAdSize(size)
        view.adListener = object : AdListener() {
            override fun onAdLoaded() {
                container.visibility = View.VISIBLE
            }

            override fun onAdFailedToLoad(error: LoadAdError) {
                container.visibility = View.GONE
            }
        }
        container.removeAllViews()
        container.addView(view)
        adView = view
        view.loadAd(AdRequest.Builder().build())
    }
}
