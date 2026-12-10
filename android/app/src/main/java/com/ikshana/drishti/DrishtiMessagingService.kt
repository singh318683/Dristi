package com.ikshana.drishti

import android.Manifest
import android.app.PendingIntent
import android.content.pm.PackageManager
import android.os.Build
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.net.toUri
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage

/**
 * "<astrologer> is online now". The server sends data-only messages, so this class builds the
 * notification and decides what a tap opens: the astrologer list, focused on that astrologer.
 */
class DrishtiMessagingService : FirebaseMessagingService() {
    override fun onNewToken(token: String) {
        // Handed to the site the next time the app opens (LauncherActivity).
        PushPrefs.saveToken(this, token)
    }

    override fun onMessageReceived(message: RemoteMessage) {
        val data = message.data
        if (data["type"] != "astrologer_online") return
        val astrologerId = data["astrologer_id"].orEmpty()
        if (astrologerId.isEmpty() || astrologerId.length > 100) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) return
        val open = PushPrefs.launch(this, PushPrefs.siteUrl("connect=" + android.net.Uri.encode(astrologerId)))
        val tap = PendingIntent.getActivity(
            this, astrologerId.hashCode(), open,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        val notification = NotificationCompat.Builder(this, PushPrefs.CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_drishti)
            .setContentTitle(data["title"].orEmpty().take(120))
            .setContentText(data["body"].orEmpty().take(200))
            .setAutoCancel(true)
            .setContentIntent(tap)
            .build()
        try {
            NotificationManagerCompat.from(this).notify(astrologerId.hashCode(), notification)
        } catch (error: SecurityException) {
            Log.w("Drishti", "Notification blocked", error)
        }
    }
}
