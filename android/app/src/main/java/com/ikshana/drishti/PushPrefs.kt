package com.ikshana.drishti

import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.core.net.toUri

/** The push token, the launch URLs that carry it to the site, and the notification channel id. */
object PushPrefs {
    const val CHANNEL_ID = "astrologer_online"
    private const val FILE = "drishti_push"
    private const val TOKEN = "token"
    private const val HANDED = "handed"

    fun token(context: Context): String =
        context.getSharedPreferences(FILE, Context.MODE_PRIVATE).getString(TOKEN, "") ?: ""

    fun saveToken(context: Context, token: String) {
        context.getSharedPreferences(FILE, Context.MODE_PRIVATE).edit().putString(TOKEN, token).apply()
    }

    /** True when this token has not been given to the site yet. */
    fun needsHandoff(context: Context, token: String): Boolean =
        token.isNotEmpty() &&
            context.getSharedPreferences(FILE, Context.MODE_PRIVATE).getString(HANDED, "") != token

    fun markHandedOff(context: Context, token: String) {
        context.getSharedPreferences(FILE, Context.MODE_PRIVATE).edit().putString(HANDED, token).apply()
    }

    /** https://host/?shell=android&push=fcm#fragment. The site reads the fragment once and clears it. */
    fun siteUrl(fragment: String): Uri {
        val base = BuildConfig.SITE_ORIGIN + "?shell=android&push=fcm"
        return (if (fragment.isEmpty()) base else base + "#" + fragment).toUri()
    }

    /**
     * Opens the site in a fresh Trusted Web Activity task at [url]. CLEAR_TASK replaces the
     * running one, so a notification tap and the token hand-off behave the same whether the
     * app is open, in the background or closed.
     */
    fun launch(context: Context, url: Uri): Intent =
        Intent(Intent.ACTION_VIEW, url, context, LauncherActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK)
}
