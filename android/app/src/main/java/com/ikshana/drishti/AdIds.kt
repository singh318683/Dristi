package com.ikshana.drishti

import android.content.Context

/**
 * Banner unit selection.
 * Release builds read admob_banner_unit_id from res/values/admob.xml.
 * Debug builds always request Google's sample anchored adaptive banner unit
 * so a debug install does not generate invalid traffic on the real unit.
 */
object AdIds {
    const val SAMPLE_BANNER_UNIT_ID = "ca-app-pub-3940256099942544/9214589741"

    fun bannerUnitId(context: Context): String {
        if (BuildConfig.DEBUG) return SAMPLE_BANNER_UNIT_ID
        return context.getString(R.string.admob_banner_unit_id)
    }
}
