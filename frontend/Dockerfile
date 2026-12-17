# syntax=docker/dockerfile:1.7

# ---------------------------------------------------------------- kiosk APK (served at /APP)
# Built from ../android (compose: additional_contexts.android). Signed with
# android/keystore/ when present (keep it: tablets only update over the same key).
FROM eclipse-temurin:17-jdk-jammy AS apk
ENV ANDROID_HOME=/opt/android GRADLE_VERSION=8.7
RUN apt-get update && apt-get install -y --no-install-recommends curl unzip && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip -o /tmp/tools.zip \
    && mkdir -p $ANDROID_HOME/cmdline-tools && unzip -q /tmp/tools.zip -d $ANDROID_HOME/cmdline-tools \
    && mv $ANDROID_HOME/cmdline-tools/cmdline-tools $ANDROID_HOME/cmdline-tools/latest && rm /tmp/tools.zip \
    && (yes | $ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager --licenses >/dev/null) \
    && $ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager "platforms;android-34" "build-tools;34.0.0" >/dev/null \
    && curl -fsSL https://services.gradle.org/distributions/gradle-${GRADLE_VERSION}-bin.zip -o /tmp/gradle.zip \
    && unzip -q /tmp/gradle.zip -d /opt && rm /tmp/gradle.zip
WORKDIR /src
COPY --from=android . .
RUN --mount=type=cache,target=/root/.gradle \
    [ -f keystore/keystore.properties ] || echo "WARNING: android/keystore missing, signing the kiosk APK with a throwaway key" ; \
    /opt/gradle-${GRADLE_VERSION}/bin/gradle --no-daemon -q assembleRelease \
    && mkdir -p /out && cp app/build/outputs/apk/release/app-release.apk /out/lumi-kiosk.apk \
    && code=$(sed -n 's/^lumiVersionCode=//p' gradle.properties) && name=$(sed -n 's/^lumiVersionName=//p' gradle.properties) \
    && sum=$(sha256sum /out/lumi-kiosk.apk | cut -d' ' -f1) && size=$(stat -c %s /out/lumi-kiosk.apk) \
    && printf '{"versionCode":%s,"versionName":"%s","sha256":"%s","size":%s}\n' "$code" "$name" "$sum" "$size" > /out/version.json

# ---------------------------------------------------------------- display + admin SPA
FROM node:22-bookworm-slim AS build
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/dist /usr/share/nginx/html
COPY --from=apk /out/ /usr/share/nginx/html/APP/
EXPOSE 80
HEALTHCHECK --interval=30s --timeout=5s CMD wget -qO- http://127.0.0.1/healthz >/dev/null || exit 1
