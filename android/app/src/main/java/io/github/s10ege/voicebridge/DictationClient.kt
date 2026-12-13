package io.github.s10ege.voicebridge

import java.io.ByteArrayOutputStream
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import org.json.JSONObject

/** A single attempt: success deletes the clip, every failure leaves it for the owner. */
class DictationClient(
    serverUrl: String,
    token: String,
    allowHttp: Boolean = false,
    private val readTimeoutMs: Int = 120_000,
) {
    private val base = validateServerUrl(serverUrl, allowHttp)
    private val bearer = token.trim().also {
        require(it.isNotEmpty() && it.all { char -> char.code in 33..126 }) {
            "Enter a bearer token without spaces or control characters."
        }
    }

    fun checkHealth() {
        val response = request("health", null)
        if (response.opt("ok") != true) throw IOException("Unexpected health response.")
    }

    fun upload(file: File): String {
        if (!file.isFile || file.length() == 0L) throw IOException("The recording is empty.")
        if (file.length() > 25L * 1024 * 1024) throw IOException("Recording exceeds 25 MB.")
        val response = request("dictate", file)
        val text = response.opt("text") as? String
            ?: throw IOException("Unexpected transcript response. Recording kept for retry.")
        if (!file.delete()) throw IOException("Sent, but could not remove recording. Discard it to avoid a duplicate paste.")
        return text
    }

    private fun request(path: String, file: File?): JSONObject {
        val connection = URI("$base/$path").toURL().openConnection() as HttpURLConnection
        try {
            connection.connectTimeout = 10_000
            connection.readTimeout = readTimeoutMs
            connection.instanceFollowRedirects = false // Never forward a bearer to a different host.
            connection.useCaches = false
            if (file != null) {
                connection.requestMethod = "POST"
                connection.doOutput = true
                connection.setRequestProperty("Authorization", "Bearer $bearer")
                connection.setRequestProperty("Content-Type", "audio/wav")
                connection.setFixedLengthStreamingMode(file.length())
                connection.outputStream.use { output -> file.inputStream().use { it.copyTo(output) } }
            }
            val code = connection.responseCode
            if (code != 200) throw IOException(when (code) {
                401 -> "Unauthorized (401). Check the bearer token."
                400 -> "Server rejected the audio (400)."
                503 -> "Laptop transcription failed (503)."
                else -> "Server returned HTTP $code."
            })
            val bytes = connection.inputStream.use { input ->
                val output = ByteArrayOutputStream()
                val buffer = ByteArray(8192)
                while (output.size() <= 1024 * 1024) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    output.write(buffer, 0, count)
                }
                output.toByteArray()
            }
            if (bytes.size > 1024 * 1024) throw IOException("Server response is too large.")
            return try {
                JSONObject(bytes.toString(Charsets.UTF_8))
            } catch (_: org.json.JSONException) {
                throw IOException("Unexpected server response.")
            }
        } finally {
            connection.disconnect()
        }
    }

    companion object {
        fun validateServerUrl(value: String, allowHttp: Boolean = false): String {
            val uri = try { URI(value.trim().trimEnd('/')) } catch (_: Exception) {
                throw IllegalArgumentException("Enter a valid HTTPS server URL.")
            }
            require((uri.scheme == "https" || (allowHttp && uri.scheme == "http")) &&
                !uri.host.isNullOrEmpty() && uri.rawUserInfo == null &&
                uri.rawQuery == null && uri.rawFragment == null && uri.port in -1..65535) {
                "Use an HTTPS server URL without credentials, query or fragment."
            }
            return uri.toASCIIString()
        }
    }
}
