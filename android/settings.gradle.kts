pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
        // Reproducible Media3 FFmpeg audio decoder release. The AAR is built
        // against Media3 1.11.1 and published with a checksum and build record.
        exclusiveContent {
            forRepository {
                ivy {
                    name = "matineeMedia3Ffmpeg"
                    url = uri("https://github.com/linusbjorklund/matinee-ffmpeg/releases/download")
                    patternLayout {
                        artifact("v[revision]/[artifact]-[revision].[ext]")
                    }
                    metadataSources {
                        artifact()
                    }
                }
            }
            filter {
                includeGroup("io.github.linusbjorklund.glimt")
            }
        }
    }
}

rootProject.name = "StoreLimitlessMobile"
include(":app")
