package com.ikshana.drishti

import android.app.Application
import android.app.NotificationChannel
import android.app.NotificationManager
import android.os.Build
import android.util.Log
import com.google.firebase.FirebaseApp
import com.google.firebase.FirebaseOptions

/**
 * Starts Firebase for push notifications, but only when the build has app/google-services.json.
 * Without it BuildConfig.PUSH_ENABLED is false and nothing here touches Firebase.
 */
class DrishtiApp : Application() {
    override fun onCreate() {
        super.onCreate()
        if (!BuildConfig.PUSH_ENABLED) return
        try {
            if (FirebaseApp.getApps(this).isEmpty()) {
                val options = FirebaseOptions.Builder()
                    .setApplicationId(BuildConfig.FIREBASE_APP_ID)
                    .setApiKey(BuildConfig.FIREBASE_API_KEY)
                    .setProjectId(BuildConfig.FIREBASE_PROJECT_ID)
                    .setGcmSenderId(BuildConfig.FIREBASE_SENDER_ID)
                    .build()
                FirebaseApp.initializeApp(this, options)
            }
            createChannel()
        } catch (error: Exception) {
            // Never stop the app from starting because push could not be set up.
            Log.e("Drishti", "Push setup failed; the app works without notifications", error)
        }
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val manager = getSystemService(NotificationManager::class.java) ?: return
        val channel = NotificationChannel(
            PushPrefs.CHANNEL_ID,
            getString(R.string.push_channel_name),
            NotificationManager.IMPORTANCE_DEFAULT,
        )
        channel.description = getString(R.string.push_channel_description)
        manager.createNotificationChannel(channel)
    }
}
