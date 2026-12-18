# Changelog

## [1.6.0](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.5.0...v1.6.0) (2026-12-18)


### Features

* **dotnet:** add restore-command to keep nuget-auth-token out of build-command ([#85](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/85)) ([9ff4509](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/9ff45099a92b1cb56d1e21dac78a81ef02ac72fc))

## [1.5.0](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.4.0...v1.5.0) (2026-12-13)


### Features

* optionally verify SonarQube baseline provenance and pin images ([#75](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/75)) ([edbcb98](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/edbcb9823cfcc6a2757a6da0a1c16c92af7fc06c))
* **workflows:** make the SonarQube readiness timeout configurable ([#79](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/79)) ([48ad48f](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/48ad48fba96f34df585d1a3f300f95aa67dbee85))


### Bug Fixes

* **baseline:** scope baseline artifacts and PR comments per project ([#78](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/78)) ([fd03c4c](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/fd03c4c9435c8b470bd2a1d78268ad537f8dcb82))

## [1.4.0](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.3.2...v1.4.0) (2026-11-19)


### Features

* **workflows:** skip the PR scan when no code changed ([#71](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/71)) ([0315eaa](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/0315eaaa103527794de5f657294423f7f7d39f78))

## [1.3.2](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.3.1...v1.3.2) (2026-11-17)


### Bug Fixes

* **workflows:** allocate a per-run compose project name and host port ([#69](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/69)) ([6d286a1](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/6d286a1a2fb3f0366fdcf9fb13dc809e5f38185d))

## [1.3.1](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.3.0...v1.3.1) (2026-11-15)


### Bug Fixes

* **action:** pass the SonarQube token to fetch_findings via the environment ([#66](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/66)) ([db9e9a2](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/db9e9a2783dcd3ce711225e0c8ca84015d300487))
* **scan:** confine project-base-dir to the caller's checkout ([#67](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/67)) ([e995245](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/e995245159b77e53d058f8c6f5e7b29ace8f20bb))
* **scan:** locate the .NET runtime for the scanner when DOTNET_ROOT is unset ([#65](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/65)) ([3447616](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/3447616491a2da4be617168ae470653e5ec943e4))

## [1.3.0](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.2.2...v1.3.0) (2026-11-15)


### Features

* **scan:** add dotnet scanner mode for C# ([#53](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/53)) ([2cbf9d0](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/2cbf9d0b97257754a7f1a5004df45a8b02ac9e5c))
* **scan:** report languages the CLI scanner cannot analyze ([#52](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/52)) ([f2bd8e6](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/f2bd8e6efed9ec5169ce680eb8285e1b46321604))
* **workflows:** run dotnet scanner mode from the reusable workflows ([#54](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/54)) ([bd2b8f0](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/bd2b8f03065db47b4a339a336c63492d3eba1e52))


### Bug Fixes

* **scan:** isolate the scanner container from the project and host network ([#63](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/63)) ([7fc20b6](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/7fc20b6d7648975ca3d1064846d469a0d13d989f))

## [1.2.2](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.2.1...v1.2.2) (2026-11-13)


### Bug Fixes

* **config:** harden configuration file and workspace path handling ([#55](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/55)) ([289beea](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/289beead0d36b6eb759b95102962374e8971fbe3))
* **scan:** pin scanner connection and runtime settings ([#57](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/57)) ([fe40e89](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/fe40e898499b321c1a21bafef708d0949739ec21))
* **workflows:** check out the action's source outside the scanned project ([#56](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/56)) ([606b39b](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/606b39bd9b99d36ae464e0fc5e413a38ce3f3d7d))

## [1.2.1](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.2.0...v1.2.1) (2026-09-23)


### Bug Fixes

* **run_scan:** root SCANNER_CACHE_DIR under RUNNER_TEMP, not bare /tmp ([#49](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/49)) ([1f293a2](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/1f293a2643726c49ad799382b179381f6351e2ca))

## [1.2.0](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.1.0...v1.2.0) (2026-09-21)


### Features

* add an opt-in runner-type input to both reusable workflows ([#48](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/48)) ([532b8b0](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/532b8b01b4431f41d0a7a652c1705ccbd5d500c0))
* Add baseline-scm-history input, disable SCM sensor on shallow baseline scan by default ([#43](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/43)) ([c51c27a](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/c51c27a71c4a3053901e0175e9476fd2525b4f87))


### Bug Fixes

* keep sonar.sources/tests at the project root, carry tests.paths via sonar.test.inclusions ([#47](https://github.com/vln-devsecops/actions-sast-sonarqube/issues/47)) ([3b916fe](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/3b916feec44d6a9473d25e342d9457f0059c1e2f))

## [1.1.0](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.0.2...v1.1.0) (2026-08-22)


### Features

* add .sastrc / .sastignore noise-reduction config files ([a6948e0](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/a6948e06bebe978e04c23a40dad301f9f73e4d54))

## [1.0.2](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.0.1...v1.0.2) (2026-08-20)


### Bug Fixes

* use job.workflow_ref, not the nonexistent github.job_workflow_ref ([5f35969](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/5f35969c6074a00813a85a3bed6894140be3de6c))

## [1.0.1](https://github.com/vln-devsecops/actions-sast-sonarqube/compare/v1.0.0...v1.0.1) (2026-08-20)


### Bug Fixes

* resolve this action's own source via job_workflow_ref, not workflow_ref ([22854e4](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/22854e4d05ca6d31851891b366628291301e9cd3))

## 1.0.0 (2026-08-18)


### Documentation

* pin the consumer example to [@v1](https://github.com/v1) instead of [@main](https://github.com/main) ([3aebddf](https://github.com/vln-devsecops/actions-sast-sonarqube/commit/3aebddf32e638c38ffa7d70fe4715d4b8753400a))
