# Solved problems

Problems already fixed that could come back somewhere else. Terms are in [GLOSSARY.md](../GLOSSARY.md). Each entry has at most five lines: what went wrong, the cause, the fix, and what stops it coming back.

## A rejected request lost its error
- Went wrong: a client uploading a large Clip sometimes saw a dropped connection instead of the 401, 400 or 413 it should have read (Windows CI failed on it).
- Cause: the Receiver replied before reading the body, then closed with bytes unread, which resets the connection and can discard the reply.
- Fix: [#73](https://github.com/s10ege/voice-for-terminal/pull/73) added safe closing; [#83](https://github.com/s10ege/voice-for-terminal/issues/83) replaces it by draining refused, valid HTTP bodies through Tornado up to a fixed deadline without buffering them, then sending the JSON error and closing the connection. The library rejects malformed HTTP.
- Stops it: `VoiceForTerminalHandler.data_received` and `post` in `laptop/voice_for_terminal/server.py`; `test_rejection_reaches_a_client_that_is_still_uploading` covers all application refusals over HTTP and HTTPS.

## Overlapping Dictations lost a Transcript
- Went wrong: two Dictations finishing together pasted the second Transcript twice and never the first.
- Cause: the clipboard write and the paste keystroke of one request ran while another request wrote the clipboard.
- Fix: [#71](https://github.com/s10ege/voice-for-terminal/pull/71). One lock covers the copy and the keystroke on every platform.
- Stops it: `_paste_lock` in `laptop/voice_for_terminal/paste.py`; tests `test_concurrent_wayland_pastes_are_serialized`, `test_macos_concurrent_dictations_do_not_interleave`, `test_overlapping_dictations_each_reach_the_wayland_paste_once`.

## A failed paste wrote the Transcript into the log
- Went wrong: on Omarchy, a paste command that failed or timed out put the complete Transcript into the Receiver's log.
- Cause: the Transcript is an argument of that command, and `str()` of Python's `CalledProcessError` and `TimeoutExpired` repeats the whole command; a traceback of the chained error does too.
- Fix: [#98](https://github.com/s10ege/voice-for-terminal/issues/98). Every paste backend reports only the tool and the reason, and raises `PasteError` with `from None`.
- Stops it: `_failure_reason` in `laptop/voice_for_terminal/paste.py`; tests `test_failed_paste_command_names_tool_and_reason_but_not_the_transcript`, `test_failed_windows_paste_names_the_reason_but_not_the_transcript`, `test_failed_omarchy_paste_keeps_the_transcript_out_of_the_log`.

## Automatic GPU mode failed when the GPU ran out of memory
- Went wrong: a Dictation failed with 503 on a computer whose GPU was too small for the model.
- Cause: automatic mode picked the GPU and never retried elsewhere.
- Fix: [#72](https://github.com/s10ege/voice-for-terminal/pull/72). In automatic mode only, an out-of-memory error while loading or transcribing frees the GPU model and retries the Clip once on the CPU; a pinned `device = "cuda"` still fails.
- Stops it: the `test_auto_cuda_*` and `test_explicit_cuda_*` tests in `laptop/tests/test_engine.py`.

## install.sh said "ready" while the new service was broken
- Went wrong: the installer reported success although the restarted service had failed to start.
- Cause: it trusted `/health`, which an older Receiver still holding the port kept answering.
- Fix: [#73](https://github.com/s10ege/voice-for-terminal/pull/73). The installer now requires the service itself to be running without restarts, and otherwise fails with a hint and the log command.
- Stops it: `test_health_check_rejects_stale_receiver_answering_while_service_crash_loops` and `test_install_rejects_stale_receiver_while_restarted_service_is_still_loading` in `laptop/tests/test_install_script.py`.

## On Windows, two programs could share the Receiver's port
- Went wrong: a new Receiver could start while a stale one held the port, and the stale one could keep answering.
- Cause: Python's `allow_reuse_address` is harmless on Linux and macOS, but on Windows it lets a second program open a port already in use.
- Fix: [#26](https://github.com/s10ege/voice-for-terminal/issues/26). Tornado sets it only on Linux and macOS, and `install.ps1` accepts `/health` only when the Receiver's own program holds the port.
- Stops it: `VoiceForTerminalServer` in `laptop/voice_for_terminal/server.py`; the taken-port steps of `test_install_upgrade_uninstall_and_purge` in `laptop/tests/test_install_windows.py`.

## install.ps1 kept going after a Windows command failed
- Went wrong: when Windows refused to remove the logon task, the uninstall would still delete the files and report success (found in review).
- Cause: commands that are functions in a PowerShell module, such as `Unregister-ScheduledTask` and `Expand-Archive`, do not see the script's `$ErrorActionPreference = 'Stop'`.
- Fix: [#26](https://github.com/s10ege/voice-for-terminal/issues/26). Such calls pass `-ErrorAction Stop` themselves when a failure must stop the installer.
- Stops it: the refused-uninstall steps of `test_install_upgrade_uninstall_and_purge`, whose fake command also comes from a module.

## Limits for connections on the same-Wi-Fi Receiver
- What it does now: the Receiver handles at most `MAX_CONNECTIONS` connections at once and closes extra ones, closes any connection that has not finished the secure handshake and request headers within `REQUEST_HEADER_TIMEOUT`, gives refused or non-POST bodies a fixed `LAN_IDLE_TIMEOUT` deadline, and resets that timer on progress only for accepted Clips.
- Fix: [#79](https://github.com/s10ege/voice-for-terminal/pull/79), [#80](https://github.com/s10ege/voice-for-terminal/pull/80).
- Stops it: tests in `laptop/tests/test_lan_server.py` (`test_connections_past_the_cap_are_closed_without_starting_more_threads`, `test_slots_are_released_when_connections_close`, `test_unfinished_connections_are_closed_and_their_slots_released`, `test_a_stalled_upload_is_closed_and_its_slot_released`, `test_refused_and_non_post_trickle_is_closed_at_deadline_and_releases_slot`, `test_a_slow_upload_that_keeps_sending_is_not_cut_off`).

## iOS async tests flaked on a cold Simulator
- Went wrong: auto-stop unit tests failed on CI only when the Simulator started cold.
- Cause: they waited 2 seconds for work on the main actor, which a cold start can stall for longer.
- Fix: [#66](https://github.com/s10ege/voice-for-terminal/pull/66). Those waits are now 30 seconds; they return as soon as the condition holds.
- Stops it: `SampleClipAudioRecorderTests` also waits 30 seconds; the iOS unit test job checks all unit test sources for timeout arguments and polling defaults below 30 seconds.

## iOS UI tests tapped a row under the home indicator
- Went wrong: the setup UI tests sometimes failed on CI because the Tailscale share sheet did not open.
- Cause: `isHittable` is true for a row with only 2 points on screen, so the tap landed on the home indicator; separately, the first share sheet on a cold Simulator took longer than the 5-second wait.
- Fix: [#94](https://github.com/s10ege/voice-for-terminal/pull/94). The scroll helpers continue until the row is clear of the home indicator or navigation bar, and the share sheet gets 30 seconds to open.
- Stops it: `scrollUntilVisible`, `scrollUpUntilVisible` and `checkTailscaleShare` in `ios/VoiceForTerminalUITests/SetupFlowUITests.swift`.

## iOS UI tests scrolled past a row
- Went wrong: the Setup Guide UI test passed on some CI runs and failed on others because it could not find a row, such as the computer choice above the Tailscale steps.
- Cause: a default `swipeUp()` moves the list almost a full screen, so a small row can jump from below the screen to above its visible part, and scrolling on only moves it further away.
- Fix: [#95](https://github.com/s10ege/voice-for-terminal/issues/95). The scroll helpers swipe with `.slow`, which moves the list by clearly less than a screen.
- Stops it: `scrollUntilVisible` and `scrollUpUntilVisible` in `ios/VoiceForTerminalUITests/SetupFlowUITests.swift`.

## macOS installer prompt tests stalled at process exit
- Went wrong: the macOS CI job ran into its 30-minute limit on a test that answers the `install.sh` shortcut prompt.
- Cause: the test pseudo-terminal echoed the typed input and nobody read it; [macOS waits for that output to drain](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/kern/kern_exit.c) when a session leader exits, even after SIGKILL.
- Fix: [#88](https://github.com/s10ege/voice-for-terminal/pull/88). The test helper turns echo off, closes the terminal before waiting for exit, and kills the whole process group on timeout.
- Stops it: `_run_with_terminal` in `laptop/tests/test_install_script_macos.py`; test `test_terminal_timeout_stops_installer_children`.

## The newest packages had no wheel for Intel Macs and macOS 13
- Went wrong: the macOS install would have tried to build `cryptography`, `zeroconf` or `av` from source, which needs compilers (found with uv's resolver, not seen on a real Mac).
- Cause: `laptop/pyproject.toml` sets no upper limits, and uv prefers the newest version even when only its source fits the Mac.
- Fix: [#97](https://github.com/s10ege/voice-for-terminal/issues/97). The macOS install passes `--only-binary :all:`, so uv picks the newest version with a wheel; the Receiver itself still installs from its folder with `-e`.
- Stops it: `install_python_package_macos` in `install.sh`; tests `test_macos_install_and_upgrade_never_build_packages_from_source` and `test_macos_without_a_complete_set_of_ready_made_packages_stops_with_one_clear_line`.

## On Windows, Ctrl+Alt is AltGr and types characters on many layouts
- Went wrong: offering a fixed list of `Ctrl+Alt` shortcuts (such as `Ctrl+Alt+V`, `B`, `J`, `Y`, `U`) would collide with characters typed via AltGr on layouts like Turkish F (which types with AltGr on `V`, `B`, `J`, `Y`, `H`, `U` and others).
- Cause: Windows treats `Ctrl+Alt` as `AltGr`, so registering a `Ctrl+Alt` hotkey on a key that produces a character or dead key under AltGr hijacks normal typing.
- Fix: [#63](https://github.com/s10ege/voice-for-terminal/issues/63). `windows_choices` probes every installed layout with `ToUnicodeEx` (with `Ctrl+Alt` held and the keep-state flag) and skips any letter that produces a character or dead key, picking from a long enough candidate list to still offer five safe choices on Turkish F.
- Stops it: `WinHotkeys.types_with_altgr` in `laptop/voice_for_terminal/win32.py`, `windows_choices` in `laptop/voice_for_terminal/hotkey.py`, and tests `test_five_choices_that_type_nothing_with_altgr`, `test_choices_avoid_altgr_characters_of_every_installed_layout`, and `test_real_layouts_keep_paste_keys_and_offer_five_choices` in `laptop/tests/test_hotkey_windows.py`.

## A question on the terminal was never asked
- Went wrong: with `ufw` on, the Linux installer always said that there was no terminal to ask on.
- Cause: Python refuses to open `/dev/tty` as text with `"r+"` (`io.UnsupportedOperation`, "not seekable"), and that error is an `OSError`, the same as for a missing terminal. The tests used a stand-in for the question.
- Fix: [#106](https://github.com/s10ege/voice-for-terminal/issues/106). `/dev/tty` is opened once for writing and once for reading.
- Stops it: `test_question_is_asked_and_answered_on_a_real_terminal` in `laptop/tests/test_firewall.py` and `test_piped_install_asks_before_it_opens_the_ufw_port` in `laptop/tests/test_install_script.py`, both with a real pseudo-terminal.

## A failed update stopped the Receiver at its next start
- Went wrong: after an update that could not download its packages, the next start failed with "No module named 'tornado'".
- Cause: `install.sh` put the new source in place before its packages, and the virtualenv runs the Receiver straight from that source (an editable install).
- Fix: [#106](https://github.com/s10ege/voice-for-terminal/issues/106). Until the packages are in, a run that ends for any reason, also with Ctrl+C, puts the old source and the old virtualenv back; after a killed run the next one does that first.
- Stops it: `begin_update`, `undo_update` and `finish_update` in `install.sh`; tests `test_update_that_stops_before_its_packages_are_in_puts_the_old_version_back` and `test_macos_update_interrupted_while_it_swaps_the_source_puts_the_old_version_back`.

## A proxy hid the Receiver on the same computer
- Went wrong: with `http_proxy` or `all_proxy` set, the installer waited 300 seconds for a healthy Receiver and then failed without a Pairing QR code.
- Cause: `curl` also sends requests for `127.0.0.1` to the proxy unless `no_proxy` names it; Python's `urllib` does the same.
- Fix: [#106](https://github.com/s10ege/voice-for-terminal/issues/106). The `/health` call in `install.sh` passes `--noproxy '*'`.
- Stops it: `receiver_answers` in `install.sh`; test `test_real_curl_against_local_health_endpoint`, which also runs with a proxy set.

## The Linux and macOS installer works the same from any folder
- What it does now: `install.sh` continues in the home folder and sets `PYTHONSAFEPATH=1`, so Python and `uv` use only the Receiver's own modules and settings. Relative paths in the variables it knows (its own, and the usual ones of `uv`, `pip` and certificates) still count from the folder they are in.
- Fix: [#106](https://github.com/s10ege/voice-for-terminal/issues/106).
- Stops it: `work_from_home_folder` in `install.sh`; tests `test_install_and_uninstall_work_the_same_from_any_folder`, `test_install_works_the_same_from_any_folder` and `test_relative_repository_path_is_read_from_the_folder_the_installer_starts_in`.

## Pull request text can pick up log lines
- The review pipeline copies live logs into its evidence, so check the pull request description for local details before merging.

## Pairing save errors disappeared behind setup
- Went wrong: Save & Test closed its confirmation after a Keychain failure without explaining why setup stopped.
- Cause: confirmation failures used a Settings-only error while setup displayed connection status.
- Fix: confirmation failures now set the connection status shared by Settings and setup; only successful health checks enable Done.
- Stops it: both screens consume the same `ConnectionStatus`; `SetupFlowTests.testOnlyAConnectedStatusMovesTheFlowOn` covers completion gating for failures and both routes.
