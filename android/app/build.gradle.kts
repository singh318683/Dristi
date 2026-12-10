import groovy.json.JsonSlurper

plugins {
    id("com.android.application")
}

// Push notifications are optional. With app/google-services.json (from the Firebase console,
// for package com.ikshana.drishti) the build turns them on. Without it the app builds and
// runs as before and never touches Firebase. No Google Services Gradle plugin is needed:
// the values are read here and passed to FirebaseOptions in DrishtiApp.
val firebaseValues: Map<String, String> = run {
    val file = file("google-services.json")
    if (!file.isFile) return@run emptyMap()
    try {
        @Suppress("UNCHECKED_CAST")
        val root = JsonSlurper().parse(file) as Map<String, Any?>
        @Suppress("UNCHECKED_CAST")
        val info = root["project_info"] as Map<String, Any?>
        @Suppress("UNCHECKED_CAST")
        val clients = root["client"] as List<Map<String, Any?>>
        val client = clients.firstOrNull {
            @Suppress("UNCHECKED_CAST")
            val android = (it["client_info"] as Map<String, Any?>)["android_client_info"] as Map<String, Any?>
            android["package_name"] == "com.ikshana.drishti"
        } ?: return@run emptyMap()
        @Suppress("UNCHECKED_CAST")
        val appId = (client["client_info"] as Map<String, Any?>)["mobilesdk_app_id"] as String
        @Suppress("UNCHECKED_CAST")
        val apiKey = ((client["api_key"] as List<Map<String, Any?>>).first())["current_key"] as String
        mapOf(
            "appId" to appId,
            "apiKey" to apiKey,
            "projectId" to (info["project_id"] as String),
            "senderId" to (info["project_number"] as String),
        )
    } catch (error: Exception) {
        logger.warn("google-services.json could not be read, so push is off: " + error.message)
        emptyMap()
    }
}
val pushEnabled = firebaseValues.size == 4

android {
    namespace = "com.ikshana.drishti"
    compileSdk = 36
    // AGP 9.1's default and minimum build-tools. Supports compileSdk 36.
    buildToolsVersion = "36.0.0"

    defaultConfig {
        applicationId = "com.ikshana.drishti"
        // Play Billing library 8, used by android-browser-helper billing 1.2.0, requires 23.
        minSdk = 24
        // Google Play requires new apps to target Android 16 (API 36) from 31 August 2026.
        targetSdk = 36
        versionCode = 6
        versionName = "1.2.0"

        // The site this app opens. Release builds use the production site.
        // For a staging test build, add `drishtiHost=drishti-android-staging.vercel.app`
        // to android/gradle.properties on your machine (do not commit it), or pass
        // -PdrishtiHost=... to Gradle. That host must serve its own assetlinks.json.
        val siteHost = (project.findProperty("drishtiHost") as String?)?.trim().takeUnless { it.isNullOrEmpty() }
            ?: "dristi-six.vercel.app"
        manifestPlaceholders["siteHost"] = siteHost
        buildConfigField("String", "SITE_ORIGIN", "\"https://$siteHost/\"")
        // &push=fcm tells the site this build can show notifications.
        manifestPlaceholders["pushParam"] = if (pushEnabled) "&push=fcm" else ""
        buildConfigField("boolean", "PUSH_ENABLED", pushEnabled.toString())
        buildConfigField("String", "FIREBASE_APP_ID", "\"" + (firebaseValues["appId"] ?: "") + "\"")
        buildConfigField("String", "FIREBASE_API_KEY", "\"" + (firebaseValues["apiKey"] ?: "") + "\"")
        buildConfigField("String", "FIREBASE_PROJECT_ID", "\"" + (firebaseValues["projectId"] ?: "") + "\"")
        buildConfigField("String", "FIREBASE_SENDER_ID", "\"" + (firebaseValues["senderId"] ?: "") + "\"")
    }

    buildTypes {
        release {
            // No keystore is stored in the repo. Android Studio signs the bundle
            // when Neetu uses Build > Generate Signed App Bundle. This task stays unsigned.
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
        }
    }

    buildFeatures {
        viewBinding = true
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

dependencies {
    implementation("com.google.androidbrowserhelper:androidbrowserhelper:2.7.3")
    // Play Billing Library 8.3.0. Required for Play submissions after 31 August 2026.
    // The page buys through the Digital Goods API. This app never consumes a purchase.
    implementation("com.google.androidbrowserhelper:billing:1.2.0")
    implementation("androidx.appcompat:appcompat:1.7.0")
    // Notifications when a favourite astrologer comes online. Inert without google-services.json.
    implementation("com.google.firebase:firebase-messaging:24.1.2")
}
