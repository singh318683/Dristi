package com.ikshana.drishti

import android.content.Intent
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.util.Log
import com.google.androidbrowserhelper.trusted.TwaLauncher

/**
 * Opens https://dristi-six.vercel.app/?shell=android in the WebView shell.
 * A Trusted Web Activity is drawn by Chrome across the whole screen, so a native
 * AdMob banner cannot sit under the page there. The WebView shell keeps Play
 * Billing through window.DrishtiPlay. This class does not acknowledge or consume
 * a purchase; the server does that after an answer starts.
 */
class LauncherActivity : com.google.androidbrowserhelper.trusted.LauncherActivity() {
    override fun shouldLaunchImmediately(): Boolean = isOnline()

    override fun onCreate(savedInstanceState: android.os.Bundle?) {
        try {
            super.onCreate(savedInstanceState)
        } catch (error: Exception) {
            // The helper toggles ManageDataLauncherActivity from inside onCreate.
            // A failure there used to kill the process on Android 12. The component
            // is declared in the manifest; this catch is so a rejected toggle still
            // cannot stop the site from opening.
            Log.e(TAG, "Launcher onCreate failed; opening the site another way", error)
            if (!isFinishing) openShell()
            return
        }
        if (!isOnline() && !isFinishing) {
            startActivity(Intent(this, OfflineActivity::class.java))
            finish()
        }
    }

    override fun launchTwa() {
        // Chrome owns the Trusted Web Activity window, so the banner is hosted
        // by SiteActivity instead. openShell finishes this launcher.
        openShell()
    }

    override fun getFallbackStrategy(): TwaLauncher.FallbackStrategy {
        // A device without a Trusted Web Activity browser still gets the site, and
        // window.DrishtiPlay, without consuming the Play purchase.
        return TwaLauncher.FallbackStrategy { context, _, _, done ->
            context.startActivity(Intent(context, SiteActivity::class.java))
            done?.run()
        }
    }

    private fun openShell() {
        val next = if (isOnline()) SiteActivity::class.java else OfflineActivity::class.java
        startActivity(Intent(this, next))
        finish()
    }

    private fun isOnline(): Boolean {
        val manager = getSystemService(ConnectivityManager::class.java) ?: return true
        val network = manager.activeNetwork ?: return false
        val caps = manager.getNetworkCapabilities(network) ?: return false
        return caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
    }

    private companion object {
        const val TAG = "Drishti"
    }
}
