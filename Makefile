# The Gradle build runs on JDK 17, chosen by android/gradle/gradle-daemon-jvm.properties,
# so JAVA_HOME doesn't need to be set and the default `java` can be any version.

.PHONY: build-android-app

# Release APK, signed with the debug key (personal use).
# Output: android/app/build/outputs/apk/release/app-release.apk
build-android-app:
	cd android && ./gradlew assembleRelease
