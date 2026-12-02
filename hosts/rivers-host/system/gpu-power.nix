{ pkgs, ... }:

let
  # Immutable code and isolated Python: no privileged execution from the checkout.
  gpuPowerRoot = pkgs.writeShellScriptBin "gpu-power-root" ''
    exec ${pkgs.python3}/bin/python3 -I ${./scripts/gpu-power.py} "$@"
  '';
  gpuPower = pkgs.writeShellScriptBin "gpu-power" ''
    set -eu
    if [ "$#" -ne 1 ]; then
      echo "Usage: gpu-power {status|high|compute|auto|profile_standard}" >&2
      exit 2
    fi
    case "$1" in
      status) exec ${gpuPowerRoot}/bin/gpu-power-root status ;;
      high|compute|auto|profile_standard)
        exec /run/wrappers/bin/sudo -n ${gpuPowerRoot}/bin/gpu-power-root "$1"
        ;;
      *) echo "Unknown GPU power mode: $1" >&2; exit 2 ;;
    esac
  '';

  systemctl = "${pkgs.systemd}/bin/systemctl";
  sessionUnits = "niri.service niri-desktop.target graphical-session.target xdg-desktop-autostart.target";
  sessionBus = ''
    XDG_RUNTIME_DIR="/run/user/$(${pkgs.coreutils}/bin/id -u)"
    export XDG_RUNTIME_DIR
    export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
  '';
  gpuStack = pkgs.writeShellApplication {
    name = "gpu-stack";
    text = ''
      usage() {
        echo 'gpu-stack [status|off|on]'
        echo 'gpu-stack power {status|auto|compute|high|profile_standard}'
      }
      if [[ ''${1:-} == power && $# == 2 ]]; then
        exec ${gpuPower}/bin/gpu-power "$2"
      fi
      if (( $# > 1 )); then usage >&2; exit 2; fi
      case "''${1-status}" in
        status)
          ${sessionBus}
          state=$(${systemctl} show display-manager.service --property=ActiveState --value)
          printf '%-32s %s\n' display-manager.service "$state"
          if [[ -S $XDG_RUNTIME_DIR/bus ]]; then
            for unit in ${sessionUnits} xdg-desktop-portal.service; do
              state=$(${systemctl} --user show "$unit" --property=ActiveState --value)
              printf '%-32s %s\n' "$unit" "$state"
            done
          fi
          ;;
        off|on)
          unit=display-manager.service
          if [[ $1 == off ]]; then
            echo '正在关闭图形会话，桌面应用将退出。'
            unit=gpu-stack-off.service
          fi
          exec /run/wrappers/bin/sudo -n ${systemctl} --job-mode=fail start "$unit"
          ;;
        help|-h|--help) usage ;;
        *) usage >&2; exit 2 ;;
      esac
    '';
  };
in
{
  environment.systemPackages = [ gpuPower gpuStack ];
  # Starting this oneshot stops greetd before the user's graphical units.
  # It survives the terminal that requested the stop.
  systemd.services.gpu-stack-off = {
    description = "Stop the rivers graphical session";
    conflicts = [ "greetd.service" ];
    after = [ "greetd.service" ];
    serviceConfig = {
      Type = "oneshot";
      User = "rivers";
      TimeoutStartSec = "90s";
    };
    script = ''
      set -eu
      ${sessionBus}
      if [[ -S $XDG_RUNTIME_DIR/bus ]]; then
        ${systemctl} --user stop ${sessionUnits}
        for unit in ${sessionUnits}; do
          state=$(${systemctl} --user show "$unit" --property=ActiveState --value)
          [[ $state == inactive ]] || { echo "$unit: $state" >&2; exit 1; }
        done
      fi
    '';
  };
  security.sudo.extraRules = [
    {
      users = [ "rivers" ];
      commands =
        map
          (mode: {
            command = "${gpuPowerRoot}/bin/gpu-power-root ${mode}";
            options = [ "NOPASSWD" ];
          })
          [
            "high"
            "compute"
            "auto"
            "profile_standard"
          ]
        ++ map (unit: {
          command = "${systemctl} --job-mode=fail start ${unit}";
          options = [ "NOPASSWD" ];
        }) [ "gpu-stack-off.service" "display-manager.service" ];
    }
  ];
}
