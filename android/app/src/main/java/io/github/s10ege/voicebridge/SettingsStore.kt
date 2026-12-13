package io.github.s10ege.voicebridge

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/** Credential-encrypted storage: available after first unlock, never device-protected. */
class SettingsStore(context: Context) {
    val preferences = context.getSharedPreferences("voicebridge", Context.MODE_PRIVATE)
    val pendingClip = File(context.noBackupFilesDir, "pending.wav")
    val recordingClip = File(context.noBackupFilesDir, "recording.wav")
    val serverUrl: String get() = preferences.getString("server", "") ?: ""
    val lastTranscript: String get() = preferences.getString("transcript", "") ?: ""
    val status: String get() = preferences.getString("status", "") ?: ""

    @Synchronized fun token(): String {
        val stored = preferences.getString("token", null) ?: return ""
        val data = Base64.decode(stored, Base64.NO_WRAP)
        require(data.size >= 28) { "Stored token is invalid. Enter it again." }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, data.copyOfRange(0, 12)))
        return cipher.doFinal(data.copyOfRange(12, data.size)).toString(Charsets.UTF_8)
    }

    @Synchronized fun save(server: String, newToken: String) {
        check(!DictationService.busy) { "Wait for dictation to finish before changing settings." }
        val url = DictationClient.validateServerUrl(server, BuildConfig.DEBUG)
        val secret = newToken.trim().ifEmpty { token() }
        // Use the client's validation without making a network request.
        DictationClient(url, secret, BuildConfig.DEBUG)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val encrypted = cipher.iv + cipher.doFinal(secret.toByteArray(Charsets.UTF_8))
        check(preferences.edit().putString("server", url)
            .putString("token", Base64.encodeToString(encrypted, Base64.NO_WRAP)).commit()) {
            "Could not save settings."
        }
    }

    fun client() = DictationClient(serverUrl, token(), BuildConfig.DEBUG)

    fun statusText(context: Context): String {
        val previous = status
        return when {
            DictationService.busy -> context.getString(if (DictationService.recording) R.string.listening else R.string.uploading)
            previous == context.getString(R.string.listening) || previous == context.getString(R.string.uploading) ->
                context.getString(if (pendingClip.exists()) R.string.unsent_clip else R.string.interrupted)
            else -> previous.ifEmpty { context.getString(R.string.ready) }
        }
    }

    fun updateStatus(value: String) {
        preferences.edit().putString("status", value)
            .putLong("status_revision", android.os.SystemClock.elapsedRealtimeNanos()).apply()
    }
    fun saveTranscript(value: String) { preferences.edit().putString("transcript", value).apply() }

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(KEY_ALIAS, null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder(KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setUserAuthenticationRequired(false)
                .build())
        }.generateKey()
    }

    companion object {
        private const val KEY_ALIAS = "voicebridge-token-v1"
    }
}
