import java.io.FileInputStream
import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

val keystorePropsFile = rootProject.file("keystore.properties")
val keystoreProps = Properties()
if (keystorePropsFile.exists()) {
    FileInputStream(keystorePropsFile).use { keystoreProps.load(it) }
}

android {
    namespace = "com.bilimcp.app"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.bilimcp.app"
        minSdk = 24
        targetSdk = 35
        versionCode = 400
        versionName = "0.4.0"
        ndk {
            abiFilters += listOf("arm64-v8a", "x86_64")
        }
    }

    signingConfigs {
        if (keystorePropsFile.exists()) {
            create("release") {
                storeFile = rootProject.file(keystoreProps.getProperty("storeFile"))
                storePassword = keystoreProps.getProperty("storePassword")
                keyAlias = keystoreProps.getProperty("keyAlias")
                keyPassword = keystoreProps.getProperty("keyPassword")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release")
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
    packaging {
        resources.excludes += setOf("META-INF/AL2.0", "META-INF/LGPL2.1")
    }
}

val pythonSrcDir = layout.buildDirectory.dir("generated/python").get().asFile
val syncPython = tasks.register<Sync>("syncPython") {
    from(project.rootProject.projectDir.parentFile.resolve("bili_mcp")) {
        into("bili_mcp")
        exclude("**/__pycache__/**", "**/*.pyc")
    }
    into(pythonSrcDir)
}
tasks.named("preBuild") {
    dependsOn(syncPython)
}
tasks.matching { it.name.contains("PythonSources") }.configureEach {
    dependsOn(syncPython)
}

chaquopy {
    defaultConfig {
        version = "3.12"
        buildPython("/usr/bin/python3.12")
        pip {
            install("requests>=2.31")
            install("qrcode>=7.4")
            install("websocket-client>=1.7")
        }
    }
    sourceSets {
        getByName("main") {
            setSrcDirs(
                listOf(
                    file("src/main/python").absolutePath,
                    pythonSrcDir.absolutePath
                )
            )
        }
    }
}
