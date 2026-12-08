plugins {
    id("com.android.application")
    kotlin("android")
}

// §3.2: the page half of the bridge is NativeMicScript.swift's JavaScript,
// pulled out at build time so iOS and Android cannot drift. The output lives
// in build/ and is added as an asset source; nothing generated is committed.
val nativeMicSwift = rootProject.file("../vori-ios/Sources/NativeMicScript.swift")
val generatedAssets = layout.buildDirectory.dir("generated/ginuAssets")

val extractNativeMicScript = tasks.register("extractNativeMicScript") {
    val swift = nativeMicSwift
    val outDir = generatedAssets
    inputs.file(swift)
    outputs.dir(outDir)
    doLast {
        fun fail(why: String): Nothing = throw GradleException("${swift.path}: $why")
        val text = swift.readText()
        val open = "return #\"\"\""
        val close = "\"\"\"#"
        val opens = text.split(open).size - 1
        if (opens != 1) fail("expected exactly one `$open`, found $opens")
        val bodyStart = text.indexOf('\n', text.indexOf(open)) + 1
        val closeAt = text.indexOf(close, bodyStart)
        if (bodyStart == 0 || closeAt < 0) fail("no closing `$close` after `$open`")
        // A multi-line raw string ends before the line break that precedes its
        // closing delimiter, and strips that delimiter's indentation from
        // every line.
        val lineStart = text.lastIndexOf('\n', closeAt - 1) + 1
        val indent = text.substring(lineStart, closeAt)
        if (indent.isNotBlank()) fail("`$close` is not on a line of its own")
        var body = text.substring(bodyStart, lineStart).removeSuffix("\n")
        if (indent.isNotEmpty()) body = body.lines().joinToString("\n") { it.removePrefix(indent) }
        val interpolation = "\\#(enabled ? \"true\" : \"false\")"
        val escapes = body.split("\\#").size - 1
        val interpolations = body.split(interpolation).size - 1
        if (escapes != 1 || interpolations != 1) {
            fail("expected exactly one interpolation `$interpolation` and no other `\\#` escape, " +
                 "found $interpolations interpolation(s) and $escapes escape(s)")
        }
        val js = body.replace(interpolation, "__VORI_NATIVE_MIC_ENABLED__")
        val dir = outDir.get().asFile
        dir.mkdirs()
        File(dir, "native-mic.js").writeText(js + "\n")
    }
}

tasks.named("preBuild") { dependsOn(extractNativeMicScript) }

android {
    namespace = "ai.ginu.android"
    compileSdk = 36
    buildToolsVersion = "35.0.0"

    defaultConfig {
        applicationId = "ai.ginu.android"
        minSdk = 29
        targetSdk = 36
        versionCode = 2
        versionName = "0.3.2"

        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        buildConfig = true
    }

    sourceSets["main"].assets.srcDir(generatedAssets)
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.activity.ktx)
    implementation(libs.androidx.webkit)
    implementation(libs.play.services.code.scanner)
    testImplementation(libs.junit)
}
