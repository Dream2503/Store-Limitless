plugins {
    id("com.android.application") version "8.13.2" apply false
    id("org.jetbrains.kotlin.android") version "2.2.21" apply false
    id("com.chaquo.python") version "17.2.0" apply false
}

// Keep every Android Gradle output in the repository-level build directory,
// rather than creating android/build or android/app/build.
val repositoryBuildDirectory = rootProject.layout.projectDirectory.dir("../.android-build/gradle")
rootProject.layout.buildDirectory.set(repositoryBuildDirectory)

subprojects {
    layout.buildDirectory.set(repositoryBuildDirectory)
}
