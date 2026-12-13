package io.github.s10ege.voicebridge

import java.io.Closeable
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder

/** PCM16, mono, 16 kHz. Finalizes RIFF lengths before the clip becomes retryable. */
class WavFile(file: File) : Closeable {
    private val output = RandomAccessFile(file, "rw").apply {
        setLength(0)
        write(ByteArray(44))
    }
    private var samples = 0

    fun append(buffer: ShortArray, count: Int) {
        val bytes = ByteBuffer.allocate(count * 2).order(ByteOrder.LITTLE_ENDIAN)
        for (i in 0 until count) bytes.putShort(buffer[i])
        output.write(bytes.array())
        samples += count
    }

    override fun close() {
        try {
            val header = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN)
            header.put("RIFF".toByteArray(Charsets.US_ASCII)).putInt(36 + samples * 2)
            header.put("WAVEfmt ".toByteArray(Charsets.US_ASCII)).putInt(16)
            header.putShort(1).putShort(1).putInt(16000).putInt(32000)
            header.putShort(2).putShort(16)
            header.put("data".toByteArray(Charsets.US_ASCII)).putInt(samples * 2)
            output.seek(0)
            output.write(header.array())
            output.fd.sync()
        } finally {
            output.close()
        }
    }
}
