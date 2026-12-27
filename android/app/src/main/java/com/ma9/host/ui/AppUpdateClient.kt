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
        private val manifestUri = URI("https://racepick.cn/ma9-rules/app_latest.json")
        private const val maxManifestBytes = 16 * 1024L
        private const val maxApkBytes = 250 * 1024 * 1024L
        private const val retentionMs = 24 * 60 * 60 * 1000L

        internal fun isReleaseName(value: String): Boolean =
            value.matches(Regex("[0-9][0-9A-Za-z.+_-]{0,39}"))

        internal fun isApkUri(endpoint: URI, uri: URI): Boolean =
            uri.scheme == "https" && uri.host == endpoint.host && uri.port == endpoint.port &&
                uri.rawUserInfo == null && uri.rawQuery == null && uri.rawFragment == null &&
                uri.rawPath.matches(Regex("/ma9-rules/[0-9A-Za-z][0-9A-Za-z._-]*[.]apk"))
    }

    data class Release(val versionCode: Long, val versionName: String, val uri: URI, val bytes: Long, val sha256: String)

    private val app = context.applicationContext
    private val packages = app.packageManager

    @Suppress("DEPRECATION")
    private val signatureFlag = if (Build.VERSION.SDK_INT >= 28) {
        PackageManager.GET_SIGNING_CERTIFICATES
    } else PackageManager.GET_SIGNATURES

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
        require(manifest.opt("schema_version") == 1)
        require(manifest.opt("package_name") == info.packageName)
        val version = positiveInteger(manifest.opt("version_code"))
        val name = manifest.get("version_name") as? String ?: error("invalid version name")
        val length = positiveInteger(manifest.opt("apk_bytes"))
        val sha = manifest.get("sha256") as? String ?: error("invalid digest")
        val uri = URI(manifest.get("apk_url") as? String ?: error("invalid URL"))
        require(isReleaseName(name) && length <= maxApkBytes && sha.matches(Regex("[0-9a-f]{64}")))
        require(isApkUri(manifestUri, uri))
        return if (version > versionCode(info)) Release(version, name, uri, length, sha) else null
    }

    fun download(release: Release): File {
        val dir = File(app.cacheDir, "app-update")
        check(dir.isDirectory || dir.mkdirs())
        // These files may still be in use by the system installer after MainActivity has closed.
        val staleBefore = System.currentTimeMillis() - retentionMs
        dir.listFiles()?.filter { it.lastModified() < staleBefore }?.forEach { it.delete() }
        val archive = File.createTempFile("update-", ".apk", dir)
        try {
            val hash = MessageDigest.getInstance("SHA-256")
            val length = get(release.uri, release.bytes) { body, advertised ->
                require(advertised < 0 || advertised == release.bytes)
                archive.outputStream().buffered().use { output ->
                    copyBounded(body, release.bytes) { buffer, count ->
                        hash.update(buffer, 0, count)
                        output.write(buffer, 0, count)
                    }
                }
            }
            require(length == release.bytes)
            require(hex(hash.digest()) == release.sha256)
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

    private fun <T> get(uri: URI, maxBytes: Long, read: (InputStream, Long) -> T): T {
        val connection = uri.toURL().openConnection() as HttpsURLConnection
        try {
            connection.instanceFollowRedirects = false
            connection.connectTimeout = 8_000
            connection.readTimeout = 12_000
            connection.setRequestProperty("Accept-Encoding", "identity")
            require(connection.responseCode == HttpsURLConnection.HTTP_OK)
            val encoding = connection.contentEncoding
            require(encoding == null || encoding.equals("identity", ignoreCase = true))
            val length = connection.contentLengthLong
            require(length < 0 || length in 1..maxBytes)
            return connection.inputStream.use { read(it, length) }
        } finally {
            connection.disconnect()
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

    private fun positiveInteger(value: Any?): Long {
        val number = when (value) {
            is Int -> value.toLong()
            is Long -> value
            else -> error("expected integer")
        }
        require(number > 0)
        return number
    }

    @Suppress("DEPRECATION")
    private fun versionCode(info: PackageInfo): Long =
        if (Build.VERSION.SDK_INT >= 28) info.longVersionCode else info.versionCode.toLong()

    @Suppress("DEPRECATION")
    private fun signers(info: PackageInfo): Set<String> {
        val signatures = if (Build.VERSION.SDK_INT >= 28) {
            info.signingInfo?.apkContentsSigners
        } else info.signatures
        val digest = MessageDigest.getInstance("SHA-256")
        return signatures.orEmpty().mapTo(mutableSetOf()) { hex(digest.digest(it.toByteArray())) }
    }

    private fun hex(bytes: ByteArray): String = bytes.joinToString("") { "%02x".format(it) }
}
