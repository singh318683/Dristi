package com.ikshana.drishti

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.util.Log
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import androidx.core.net.toUri
import com.google.firebase.messaging.FirebaseMessaging

/**
 * The site opens drishti://push?astro=ID after someone saves a favourite or taps "Notify me".
 * This asks Android for the notification permission, gets the Firebase token, and reopens the
 * site with the token in the address (#dpush=...). The site registers it with the server.
 * No screen of its own: the theme is translucent.
 */
class PushSetupActivity : AppCompatActivity() {
    private var astro = ""

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        astro = intent?.data?.getQueryParameter("astro").orEmpty().take(100)
        if (!BuildConfig.PUSH_ENABLED) {
            finishToSite("")
            return
        }
        val needsPermission = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        if (needsPermission) {
            ActivityCompat.requestPermissions(this, arrayOf(Manifest.permission.POST_NOTIFICATIONS), REQUEST)
        } else {
            fetchToken()
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQUEST) return
        if (grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED) fetchToken()
        else finishToSite("perm=denied")
    }

    private fun fetchToken() {
        try {
            FirebaseMessaging.getInstance().token.addOnCompleteListener { task ->
                val token = if (task.isSuccessful) task.result.orEmpty() else ""
                if (token.isEmpty()) {
                    Log.w("Drishti", "No push token", task.exception)
                    finishToSite("")
                } else {
                    PushPrefs.saveToken(this, token)
                    PushPrefs.markHandedOff(this, token)
                    finishToSite("dpush=" + android.net.Uri.encode(token) + "&perm=granted")
                }
            }
        } catch (error: Exception) {
            Log.e("Drishti", "Push token request failed", error)
            finishToSite("")
        }
    }

    private fun finishToSite(fragment: String) {
        val extra = if (astro.isNotEmpty()) "connect=" + android.net.Uri.encode(astro) else ""
        val joined = listOf(fragment, extra).filter { it.isNotEmpty() }.joinToString("&")
        startActivity(PushPrefs.launch(this, PushPrefs.siteUrl(joined)))
        finish()
    }

    private companion object {
        const val REQUEST = 4021
    }
}
