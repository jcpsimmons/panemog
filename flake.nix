{
  description = "Configurable multi-agent Zellij grid with live color-coding, floating mission control, and 1-3 word task titles";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
  };

  outputs = { self, nixpkgs }:
    let
      systems = [
        "aarch64-darwin"
        "x86_64-darwin"
        "aarch64-linux"
        "x86_64-linux"
      ];
      forAllSystems = f:
        nixpkgs.lib.genAttrs systems (system: f (import nixpkgs { inherit system; }));
    in
    {
      packages = forAllSystems (pkgs:
        let
          panemog = pkgs.python3Packages.buildPythonApplication {
            pname = "panemog";
            version = "0.8.3";
            pyproject = true;

            src = self;

            build-system = [ pkgs.python3Packages.setuptools ];

            nativeBuildInputs = [ pkgs.installShellFiles ];

            makeWrapperArgs = [
              "--prefix"
              "PATH"
              ":"
              (pkgs.lib.makeBinPath [ pkgs.zellij ])
            ];

            nativeCheckInputs = [
              pkgs.python3Packages.unittestCheckHook
              pkgs.git
            ];

            preCheck = ''
              export PANEMOG_STATE_DIR="$(mktemp -d)"
            '';

            unittestFlags = [
              "-s"
              "tests"
            ];

            pythonImportsCheck = [ "panemog" ];

            postInstall = pkgs.lib.optionalString
              (pkgs.stdenv.buildPlatform.canExecute pkgs.stdenv.hostPlatform) ''
              installShellCompletion --cmd mog \
                --zsh <($out/bin/mog completion zsh)
            '';

            meta = with pkgs.lib; {
              description = "Configurable multi-agent Zellij workspace with live task titles and floating mission control";
              homepage = "https://github.com/jcpsimmons/panemog";
              license = licenses.mit;
              mainProgram = "mog";
              platforms = platforms.unix;
            };
          };
        in
        {
          inherit panemog;
          default = panemog;
        });

      apps = forAllSystems (pkgs: {
        default = {
          type = "app";
          program = "${self.packages.${pkgs.stdenv.hostPlatform.system}.default}/bin/mog";
          meta.description = "Launch or manage the panemog multi-agent Zellij grid";
        };
      });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [
            pkgs.python3
            pkgs.zellij
          ];
        };
      });
    };
}
