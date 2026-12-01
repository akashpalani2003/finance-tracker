plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.akash.smsrelay"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.akash.smsrelay"
        minSdk = 26
        targetSdk = 35
        versionCode = 4
        versionName = "1.3"
    }

    buildTypes {
        // Identical to debug except that it may talk plain HTTP to 10.0.2.2, the
        // emulator's name for the Mac — see src/emulator/res/xml. For testing only.
        create("emulator") {
            initWith(getByName("debug"))
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    lint {
        // A one-person app in one language; string resources would only add indirection.
        disable += "SetTextI18n"
    }
    sourceSets {
        getByName("main").java.srcDirs("src/main/kotlin")
        getByName("test").java.srcDirs("src/test/kotlin")
    }
}

// No AndroidX, no Play services: the platform APIs cover SMS, jobs and HTTP,
// and every dependency is one more thing to keep building on a laptop that
// only touches this project now and then.
dependencies {
    testImplementation("junit:junit:4.13.2")
}
