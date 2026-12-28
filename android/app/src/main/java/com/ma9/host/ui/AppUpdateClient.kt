package com.ma9.host.ui

import android.content.Context
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.os.Build
import org.json.JSONObject
import org.json.JSONTokener
import java.io.File
import java.io.InputStream
import java.net.URI
import java.security.MessageDigest
import javax.net.ssl.HttpsURLConnection

internal class AppUpdateClient(context: Context) {
    companion object {
        @Suppress("DEPRECATION")
        internal fun signatureFlags(api: Int): Int = when {
            api < 28 -> PackageManager.GET_SIGNATURES
            api <= 32 -> PackageManager.GET_SIGNING_CERTIFICATES or PackageManager.GET_SIGNATURES
            else -> PackageManager.GET_SIGNING_CERTIFICATES
        }

        // An empty modern result fails closed. Never combine historical and current keys.
        internal fun effectiveSigners(api: Int, current: Set<String>?, legacy: Set<String>): Set<String> =
            when {
                api < 28 -> legacy
                current != null -> current
                api <= 32 -> legacy
                else -> emptySet()
            }

        private val manifestUri = URI("https://racepick.cn/ma9-rules/app_latest.json")
        private const val maxManifestBytes = 16 * 1024L
        private const val maxApkBytes = 250 * 1024 * 1024L
        private const val retentionMs = 24 * 60 * 60 * 1000L

        private const val maxApkRedirects = 5
        internal fun isGetRedirect(status: Int): Boolean = when (status) {
            301, 302, 303, 307, 308 -> true
            else -> false
        }
        private val releaseName = Regex("[0-9][0-9A-Za-z.+_-]{0,39}")
        private val groupNumber = Regex("[1-9][0-9]{4,14}")
        private val sha256 = Regex("[0-9a-f]{64}")

        internal fun isHttpsUri(uri: URI): Boolean =
            uri.scheme.equals("https", ignoreCase = true) && uri.host != null &&
                uri.rawUserInfo == null && (uri.port == -1 || uri.port in 1..65535)

        internal fun apkRedirect(current: URI, location: String?, redirectsLeft: Int): URI {
            require(redirectsLeft > 0 && !location.isNullOrBlank())
            val reference = URI(location)
            require(reference.rawFragment == null)
            // URI.resolve treats a query-only reference as a new path in the parent's directory.
            val target = if (location.startsWith("?")) {
                URI("${current.scheme}://${current.rawAuthority}${current.rawPath}$location")
            } else {
                current.resolve(reference)
            }
            require(isHttpsUri(target) && target != current)
            return target
        }

        internal fun parseRelease(manifest: JSONObject, packageName: String, installedVersion: Long): Release? {
            require(manifest.opt("schema_version") == 1)
            require(manifest.opt("package_name") == packageName)
            val version = positiveInteger(manifest.opt("version_code"))
            val name = requireNotNull(optionalString(manifest, "version_name"))
            require(releaseName.matches(name))
            if (version <= installedVersion) return null

            val page = optionalString(manifest, "page_url")?.let { URI(it).also { uri -> require(isHttpsUri(uri)) } }
            val group = optionalString(manifest, "group_number")?.also { require(groupNumber.matches(it)) }
            val apk = optionalString(manifest, "apk_url")?.let {
                val uri = URI(it)
                require(isHttpsUri(uri) && uri.rawFragment == null)
                val length = positiveInteger(manifest.opt("apk_bytes"))
                val hash = requireNotNull(optionalString(manifest, "sha256"))
                require(length <= maxApkBytes && sha256.matches(hash))
                Apk(uri, length, hash)
            }
            require(page != null || group != null || apk != null)
            return Release(version, name, page, group, apk)
        }

        private fun optionalString(manifest: JSONObject, key: String): String? {
            if (!manifest.has(key)) return null
            return requireNotNull(manifest.opt(key) as? String) { "expected string: $key" }
        }

        private fun positiveInteger(value: Any?): Long {
            val number = when (value) {
                is Int -> value.toLong()
                is Long -> value
                else -> throw IllegalArgumentException("expected integer")
            }
            require(number > 0)
            return number
        }
    }

    data class Apk(val uri: URI, val bytes: Long, val sha256: String)

    data class Release(
        val versionCode: Long,
        val versionName: String,
        val page: URI?,
        val groupNumber: String?,
        val apk: Apk?,
    )

    private val app = context.applicationContext
    private val packages = app.packageManager

    private val signatureFlag = signatureFlags(Build.VERSION.SDK_INT)

    private val installed: PackageInfo
        get() = packages.getPackageInfo(app.packageName, signatureFlag)

    val installedVersionName: String get() = installed.versionName.orEmpty()

    fun check(): Release? {
        val info = installed
        val manifest = get(manifestUri, maxManifestBytes) { body, _ ->
            val data = java.io.ByteArrayOutputStream()
            copyBounded(body, maxManifestBytes) { buffer, count -> data.write(buffer, 0, count) }
            val json = JSONTokener(data.toString(Charsets.UTF_8.name()))
            val parsed = json.nextValue()
            require(parsed is JSONObject && json.nextClean() == 0.toChar())
            parsed
        }
        return parseRelease(manifest, info.packageName, versionCode(info))
    }

    fun download(release: Release): File {
        val apk = requireNotNull(release.apk)
        val dir = File(app.cacheDir, "app-update")
        check(dir.isDirectory || dir.mkdirs())
        // These files may still be in use by the system installer after MainActivity has closed.
        val staleBefore = System.currentTimeMillis() - retentionMs
        dir.listFiles()?.filter { it.lastModified() < staleBefore }?.forEach { it.delete() }
        val archive = File.createTempFile("update-", ".apk", dir)
        try {
            val hash = MessageDigest.getInstance("SHA-256")
            val length = get(apk.uri, apk.bytes, maxApkRedirects) { body, advertised ->
                require(advertised < 0 || advertised == apk.bytes)
                archive.outputStream().buffered().use { output ->
                    copyBounded(body, apk.bytes) { buffer, count ->
                        hash.update(buffer, 0, count)
                        output.write(buffer, 0, count)
                    }
                }
            }
            require(length == apk.bytes)
            require(hex(hash.digest()) == apk.sha256)
            val candidate = packages.getPackageArchiveInfo(archive.absolutePath, signatureFlag)
                ?: error("invalid Android package")
            val current = installed
            require(candidate.packageName == current.packageName)
            require(versionCode(candidate) == release.versionCode && versionCode(candidate) > versionCode(current))
            require(candidate.versionName == release.versionName)
            val currentSigners = signers(current)
            require(currentSigners.isNotEmpty() && currentSigners == signers(candidate))
            return archive
        } catch (err: Exception) {
            archive.delete()
            throw err
        }
    }

    private fun <T> get(
        uri: URI,
        maxBytes: Long,
        maxRedirects: Int = 0,
        read: (InputStream, Long) -> T,
    ): T {
        var target = uri
        var redirectsLeft = maxRedirects
        while (true) {
            if (Thread.currentThread().isInterrupted) throw InterruptedException()
            require(isHttpsUri(target))
            val connection = target.toURL().openConnection() as HttpsURLConnection
            try {
                connection.instanceFollowRedirects = false
                connection.connectTimeout = 8_000
                connection.readTimeout = 12_000
                connection.setRequestProperty("Accept-Encoding", "identity")
                val status = connection.responseCode
                when {
                    isGetRedirect(status) -> {
                        target = apkRedirect(target, connection.getHeaderField("Location"), redirectsLeft)
                        redirectsLeft--
                    }
                    status == HttpsURLConnection.HTTP_OK -> {
                        val encoding = connection.contentEncoding
                        require(encoding == null || encoding.equals("identity", ignoreCase = true))
                        val length = connection.contentLengthLong
                        require(length < 0 || length in 1..maxBytes)
                        return connection.inputStream.use { read(it, length) }
                    }
                    else -> error("update request failed")
                }
            } finally {
                connection.disconnect()
            }
        }
    }

    private fun copyBounded(body: InputStream, maxBytes: Long, write: (ByteArray, Int) -> Unit): Long {
        val buffer = ByteArray(64 * 1024)
        var total = 0L
        while (true) {
            if (Thread.currentThread().isInterrupted) throw InterruptedException()
            val read = body.read(buffer)
            if (read < 0) return total
            total += read
            require(total <= maxBytes)
            write(buffer, read)
        }
    }

    @Suppress("DEPRECATION")
    private fun versionCode(info: PackageInfo): Long =
        if (Build.VERSION.SDK_INT >= 28) info.longVersionCode else info.versionCode.toLong()

    @Suppress("DEPRECATION")
    private fun signers(info: PackageInfo): Set<String> {
        val api = Build.VERSION.SDK_INT
        val digest = MessageDigest.getInstance("SHA-256")
        fun fingerprints(signatures: Array<out android.content.pm.Signature>?) =
            signatures.orEmpty().mapTo(mutableSetOf()) { hex(digest.digest(it.toByteArray())) }

        val current = if (api >= 28) info.signingInfo?.let { fingerprints(it.apkContentsSigners) } else null
        val legacy = if (api <= 32 && current == null) fingerprints(info.signatures) else emptySet()
        return effectiveSigners(api, current, legacy)
    }

    private fun hex(bytes: ByteArray): String = bytes.joinToString("") { "%02x".format(it) }
}
