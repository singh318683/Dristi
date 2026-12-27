plugins {
    id("com.android.application")
}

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
        versionCode = 5
        versionName = "1.1.0"

        // The site this app opens. Release builds use the production site.
        // For a staging test build, add `drishtiHost=drishti-android-staging.vercel.app`
        // to android/gradle.properties on your machine (do not commit it), or pass
        // -PdrishtiHost=... to Gradle. That host must serve its own assetlinks.json.
        val siteHost = (project.findProperty("drishtiHost") as String?)?.trim().takeUnless { it.isNullOrEmpty() }
            ?: "dristi-six.vercel.app"
        manifestPlaceholders["siteHost"] = siteHost
        buildConfigField("String", "SITE_ORIGIN", "\"https://$siteHost/\"")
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
    // AdMob. IDs are in res/values/admob.xml. Debug builds stay on Google's sample IDs.
    // 25.6.0 requires Kotlin 2.3. This project stays on AGP 9.1, whose built-in
    // Kotlin is 2.2.10, so 25.5.0 is the newest SDK that compiles here.
    implementation("com.google.android.gms:play-services-ads:25.5.0")
    implementation("com.google.android.ump:user-messaging-platform:4.0.0")
}
