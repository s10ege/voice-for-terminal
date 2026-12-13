package io.github.s10ege.voicebridge

import java.io.DataInputStream
import java.io.File
import java.io.IOException
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.nio.file.Files
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicReference
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test

/** Local unit tests compile against android.jar, which lacks the JDK's com.sun.net.httpserver. */
class DictationClientTest {
    private lateinit var server: ServerSocket
    private val executor = Executors.newCachedThreadPool()
    private lateinit var base: String
    private lateinit var directory: File
    private var code = 200
    private var response = "{\"text\":\"Türkçe test\"}"
    private var delay = 0L
    private val request = AtomicReference<List<String>>()
    private val body = AtomicReference<ByteArray>()
    private val paths = CopyOnWriteArrayList<String>()

    @Before fun start() {
        directory = Files.createTempDirectory("voicebridge-client").toFile()
        server = ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"))
        executor.execute {
            while (true) {
                val socket = try { server.accept() } catch (_: IOException) { break }
                executor.execute { socket.use { serve(it) } }
            }
        }
        base = "http://127.0.0.1:${server.localPort}"
    }

    /** Answers one HTTP/1.1 request, then closes the connection so the client never reuses it. */
    private fun serve(socket: Socket) {
        try {
            val input = DataInputStream(socket.getInputStream().buffered())
            val head = StringBuilder()
            while (!head.endsWith("\r\n\r\n")) head.append(input.readUnsignedByte().toChar())
            val lines = head.trim().lines()
            val (method, path) = lines.first().split(" ")
            val headers = lines.drop(1).associate {
                it.substringBefore(':').trim().lowercase() to it.substringAfter(':').trim()
            }
            paths.add(path)
            request.set(listOf(method, path, headers["authorization"] ?: "",
                headers["content-length"] ?: "", headers["content-type"] ?: ""))
            body.set(ByteArray(headers["content-length"]?.toInt() ?: 0).also { input.readFully(it) })
            if (delay > 0) Thread.sleep(delay)
            val location = if (code == 302) "Location: $base/other\r\n" else ""
            val bytes = response.toByteArray(Charsets.UTF_8)
            val status = "HTTP/1.1 $code Test\r\nContent-Length: ${bytes.size}\r\nConnection: close\r\n$location\r\n"
            socket.getOutputStream().write(status.toByteArray(Charsets.US_ASCII) + bytes)
        } catch (_: Exception) {
            // The client timed out or the test is tearing down; assertions run on the client side.
        }
    }

    @After fun stop() {
        server.close()
        executor.shutdownNow()
        directory.deleteRecursively()
    }

    private fun clip() = File(directory, "pending.wav").apply { writeBytes(byteArrayOf(1, 2, 3, 4)) }
    private fun client(timeout: Int = 1000) = DictationClient(base, " test-token ", true, timeout)

    @Test fun postsRawAudioWithLengthAndBearerThenDeletesOnSuccess() {
        val file = clip()
        assertEquals("Türkçe test", client().upload(file))
        assertEquals(listOf("POST", "/dictate", "Bearer test-token", "4", "audio/wav"), request.get())
        assertArrayEquals(byteArrayOf(1, 2, 3, 4), body.get())
        assertFalse(file.exists())
    }

    @Test fun healthRequiresOkBooleanAndUsesGetWithoutToken() {
        response = "{\"ok\":true}"
        client().checkHealth()
        assertEquals(listOf("GET", "/health", "", "", ""), request.get())
        for (invalid in listOf("{\"ok\":false}", "{\"ok\":\"true\"}", "{}", "not JSON")) {
            response = invalid
            assertThrows(IOException::class.java) { client().checkHealth() }
        }
    }

    @Test fun failureKeepsClipForExplicitRetry() {
        val file = clip()
        for (status in listOf(400, 401, 413, 503, 500, 302)) {
            code = status
            assertThrows(IOException::class.java) { client().upload(file) }
            assertTrue(file.exists())
            assertArrayEquals(byteArrayOf(1, 2, 3, 4), file.readBytes())
        }
        code = 200
        assertEquals("Türkçe test", client().upload(file))
        assertFalse(file.exists())
    }

    @Test fun neverFollowsRedirects() {
        code = 302
        assertThrows(IOException::class.java) { client().checkHealth() }
        assertEquals(listOf("/health"), paths.toList())
    }

    @Test fun malformedSuccessRetainsAudioButEmptyTranscriptIsValid() {
        val file = clip()
        for (invalid in listOf("not JSON", "{}", "{\"text\":null}", "{\"text\":4}")) {
            response = invalid
            assertThrows(IOException::class.java) { client().upload(file) }
            assertTrue(file.exists())
        }
        response = "{\"text\":\"\"}"
        assertEquals("", client().upload(file))
        assertFalse(file.exists())
    }

    @Test fun readTimeoutRetainsAudio() {
        delay = 400
        val file = clip()
        assertThrows(IOException::class.java) { client(50).upload(file) }
        assertTrue(file.exists())
    }

    @Test fun rejectsInsecureAndAmbiguousUrlsAndHeaderInjection() {
        for (invalid in listOf(base, "ftp://example.invalid", "https://user@example.invalid",
            "https://example.invalid?x=1", "https://example.invalid/#fragment", "no-url")) {
            assertThrows(IllegalArgumentException::class.java) { DictationClient(invalid, "token") }
        }
        assertThrows(IllegalArgumentException::class.java) { DictationClient(base, "", true) }
        assertThrows(IllegalArgumentException::class.java) { DictationClient(base, "a\r\nb", true) }
    }

    @Test fun rejectsEmptyAndOversizedClipsWithoutDeleting() {
        val file = clip()
        file.writeBytes(byteArrayOf())
        assertThrows(IOException::class.java) { client().upload(file) }
        assertTrue(file.exists())
        java.io.RandomAccessFile(file, "rw").use { it.setLength(25L * 1024 * 1024 + 1) }
        assertThrows(IOException::class.java) { client().upload(file) }
        assertTrue(file.exists())
    }
}
