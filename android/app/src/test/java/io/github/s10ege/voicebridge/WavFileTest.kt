package io.github.s10ege.voicebridge

import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.file.Files
import org.junit.Assert.*
import org.junit.Test

class WavFileTest {
    @Test fun framesLittleEndian16KhzMonoPcmAndFinalizesLengths() {
        val file = Files.createTempFile("voicebridge", ".wav").toFile()
        try {
            WavFile(file).use { it.append(shortArrayOf(0, 32767, -32768), 3) }
            val bytes = file.readBytes()
            val header = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
            assertEquals(50, bytes.size)
            assertEquals("RIFF", String(bytes, 0, 4, Charsets.US_ASCII))
            assertEquals(42, header.getInt(4))
            assertEquals("WAVEfmt ", String(bytes, 8, 8, Charsets.US_ASCII))
            assertEquals(1.toShort(), header.getShort(20))
            assertEquals(1.toShort(), header.getShort(22))
            assertEquals(16000, header.getInt(24))
            assertEquals(32000, header.getInt(28))
            assertEquals(16.toShort(), header.getShort(34))
            assertEquals("data", String(bytes, 36, 4, Charsets.US_ASCII))
            assertEquals(6, header.getInt(40))
            assertArrayEquals(byteArrayOf(0, 0, -1, 127, 0, -128), bytes.copyOfRange(44, 50))
        } finally {
            file.delete()
        }
    }
}
