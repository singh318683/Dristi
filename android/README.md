# Drishti for Android

This folder is an Android Studio project. It opens https://dristi-six.vercel.app in a WebView. From 1.1.0 (versionCode 5) it opens `https://dristi-six.vercel.app/?shell=android`, which turns on live astrologers inside the app only. See [PLAY_REVIEW_NOTES.md](PLAY_REVIEW_NOTES.md). The package name is `com.ikshana.drishti`. The app name on the phone is Drishti.

The page used to open as a Trusted Web Activity. Chrome draws that activity across the whole screen, and a native AdMob banner cannot sit under it. The WebView shell is what leaves a strip for the banner. Play Billing still works: the WebView sets `window.DrishtiPlay.purchase` and `window.DrishtiPlay.listPurchases`. The purchase token goes to the website, and the server checks it with Google. This app does not acknowledge or consume the purchase. The server consumes it after an answer has started, so a failed answer can be tried again with the same purchase.

Birth details saved while the app opened Chrome stay in Chrome. The WebView has its own storage. A person who signed in can load those profiles again from the account.

The project uses Android Gradle Plugin 9.1.0 and Gradle 9.3.1, which is the Gradle version the AGP 9.1 release notes list as both the minimum and the default. Kotlin is the built-in compiler from AGP 9.1 (Kotlin Gradle plugin 2.2.10 on that compatibility table). `minSdk` is 24. `compileSdk` and `targetSdk` are 36, with build-tools 36.0.0. The screen is portrait. Colours match the website: cream `#FAF7F2`, saffron `#B35A00`, indigo `#1F1A4D`.

No keystore and no password belong in this folder. `local.properties` is created by Android Studio on your machine and is not committed.

## Open it and run it

1. Install current stable Android Studio. On first launch, let it install Android SDK 36.
2. Choose File, then Open, and select this `android` folder (the folder that contains `settings.gradle.kts`).
3. After pulling a new version, choose File, then Sync Project with Gradle Files. The first sync downloads Gradle 9.3.1 and the libraries. If Studio still mentions AGP 9.5, sync again after the pull so it reads 9.1.0.
4. Plug in a phone with USB debugging, or create an emulator with a Play Store system image (API 24 or newer).
5. If Drishti from an older build is already on the phone, uninstall it first, then press Run. The app opens the live site. With no network, it shows an offline screen and a Try again button. A build from before the site-settings activity was declared crashed on open on Android 12; uninstalling clears that install.

A debug build can show the site. A $0.99 purchase works only after the app is installed from a Play testing track, the product exists, and you are a license tester. That is a Play rule, not something the debug button can skip.

## Ads

A banner sits under the page, below the site's own tab bar. It does not cover the chart, the reading, or the tabs.

The AdMob app ID is in two places, and both must stay the same:
- `app/src/main/AndroidManifest.xml`, meta-data `com.google.android.gms.ads.APPLICATION_ID`: `ca-app-pub-7991398343029209~6883096679`
- `app/src/main/res/values/admob.xml`, `admob_app_id`: `ca-app-pub-7991398343029209~6883096679`

The release banner ad unit is `admob_banner_unit_id` in `app/src/main/res/values/admob.xml`: `ca-app-pub-7991398343029209/3103633765`.

Debug builds ignore that banner unit. `AdIds.bannerUnitId` in `app/src/main/java/com/ikshana/drishti/AdIds.kt` returns Google's sample anchored adaptive banner unit `ca-app-pub-3940256099942544/9214589741`, so a debug install does not send traffic to the real unit.

Under Privacy & messaging in AdMob, publish a European regulations message and a US state regulations message if you serve those regions. The app asks for consent before it loads an ad. Where the form requires it, "Ad privacy choices" appears above the banner.

The privacy policy must say the Android app shows ads. Play Console also asks whether the app contains ads, and the advertising ID declaration applies because the Ads SDK uses it. The Play listing is https://play.google.com/store/apps/details?id=com.ikshana.drishti.

## A test build that opens the staging site

Release builds always open https://dristi-six.vercel.app. To test against the staging Vercel project, add this line to `android/gradle.properties` on your machine and sync Gradle:

```text
drishtiHost=drishti-android-staging.vercel.app
```

Run or build as usual. Remove the line (and sync again) before you build the bundle you upload for production. Do not commit it.

## Create the upload key and build a signed bundle

1. In Android Studio choose Build, then Generate Signed App Bundle or APK.
2. Choose Android App Bundle, then Next.
3. Choose Create new… under Key store path. Save the file outside the git repo, for example in your home folder. Do not put it in this project.
4. Fill in the keystore password, the key alias (for example `upload`), the key password, and your name. Android Studio writes a `.jks` file.
5. Choose the release build type and finish. Android Studio writes `app-release.aab`.

Keep the `.jks` file and both passwords. Play uses this upload key for every future update. If you lose it, you cannot ship an update with the same app unless Play App Signing still has the upload key registered and you ask Google to reset it.

To check that the project itself builds before you create a key, from this folder:

```bash
export ANDROID_HOME="$HOME/Android/Sdk"
./gradlew assembleDebug bundleRelease
```

`assembleDebug` writes a debug APK. `bundleRelease` writes an unsigned `.aab` because no keystore is configured in Gradle. The file you upload to Play is the signed bundle from the menu above, not the unsigned one.

## Fingerprints, so the URL bar goes away

The site serves `https://dristi-six.vercel.app/.well-known/assetlinks.json`. The statement lists package `com.ikshana.drishti` and the SHA-256 fingerprints from the server variable `ANDROID_SHA256_FINGERPRINTS` (comma-separated). You need two fingerprints: the upload key you just created, and the app-signing key that Play creates.

Upload key, from the `.jks` file:

```bash
keytool -list -v -keystore /path/to/your-upload.jks -alias upload
```

Copy the line that starts with `SHA256:`.

Play app-signing key, after the first bundle is uploaded:

1. Open Play Console, then the Drishti app.
2. Open Test and release, then App integrity (older consoles: Setup, then App signing).
3. Under App signing key certificate, copy SHA-256.
4. Under Upload key certificate, confirm it matches the `keytool` line. If Play shows a different upload certificate, use the one Play shows.

On the Vercel project for https://dristi-six.vercel.app, set:

```text
ANDROID_SHA256_FINGERPRINTS=AA:BB:...upload...,CC:DD:...play signing...
```

Redeploy. Open `https://dristi-six.vercel.app/.well-known/assetlinks.json` and check that both fingerprints are there. Then reinstall the app from the Play testing link. The browser bar at the top should be gone. Until this variable is set, the file is `[]` and the bar stays. That is expected.

## Internal testing and a $0.99 question

1. In Play Console create the app with package name `com.ikshana.drishti` if it is not there yet.
2. Create the one-time product `acharya_question` at $0.99 in the United States, and activate it. Choose consumable if the form asks.
3. Upload the signed `.aab` to Internal testing, add yourself as a tester, and install from the opt-in link. Use a Play Store image, not a sideloaded copy, when you want to test billing.
4. Under Settings, then License testing, add the Gmail account on the phone.
5. On the server, `PLAY_SERVICE_ACCOUNT_JSON` must be set or the question is refused even after Play takes the payment. The purchase stays unconsumed, so you can try again after the key is added.
6. Ask Acharya one question. Play should show $0.99. After the answer, ask a second question. Play should ask for $0.99 again.

License-tester purchases are not a free question for everyone else. A desktop browser still cannot start a Play purchase.
