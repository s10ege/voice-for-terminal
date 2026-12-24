import builtins
real_open = builtins.open
def open_with_own_ufw_conf(file, *args, **kwargs):
    return real_open('/home/kapaklikuyumculuk.guest/.no-mistakes/worktrees/f832894f21c6/01MAK1ECT40VK71Y3YT10RG2PX/.test-tmp/reproduce/test_a_start_file_line_that_is1/my computer/stub-state/ufw.conf' if file == '/etc/ufw/ufw.conf' else file, *args, **kwargs)
builtins.open = open_with_own_ufw_conf
