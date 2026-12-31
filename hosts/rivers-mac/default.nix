{ ... }:
{
  nixpkgs.hostPlatform = "aarch64-darwin";
  system.stateVersion = 6;
  system.primaryUser = "rivers";
  users.users.rivers.home = "/Users/rivers";
  nix.settings.experimental-features = [ "nix-command" "flakes" ];
  services.tailscale = {
    enable = true;
    overrideLocalDns = false;
  };
  system.defaults = {
    NSGlobalDomain.AppleShowAllExtensions = true;
    finder.ShowPathbar = true;
    trackpad.Clicking = true;
  };

  home-manager = {
    useGlobalPkgs = true;
    useUserPackages = true;
    users.rivers = { pkgs, ... }: {
      imports = [ ../../home/shell.nix ];
      home.stateVersion = "26.05";
      home.packages = with pkgs; [
        zellij neovim fd jq python3 uv nodejs
      ];
      programs.git = {
        enable = true;
        lfs.enable = true;
        settings = {
          init.defaultBranch = "main";
          core.editor = "nvim";
        };
      };
      programs.gh.enable = true;
    };
  };
}
