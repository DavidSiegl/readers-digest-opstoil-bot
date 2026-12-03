// Builds main and every pull request in a Multibranch Pipeline job and runs the quality
// gate (scripts/gate) on each, failing the build on GATE: ERROR or when the gate could
// not judge. For a pull request, Jenkins's GitHub App reports the result as the commit
// status continuous-integration/jenkins/pr-head, which auto-merge trusts only from that
// App, as does the ci-cd ruleset on main once agent-estate's init/github-rules.py has set
// it.
// docs/agents/README.md says how a pull request then merges; the agent-estate README,
// "Jenkins", says what the job and the agent need. Stages Version, Package and Release then
// release each merge into main that raises the version: scripts/release says what and when.
pipeline {
    // Builds run code agents wrote: only on agents that hold nothing an agent should not
    // have. Jenkins enforces that per node (Job Restrictions plugin), not this label.
    agent { label 'untrusted' }

    options {
        buildDiscarder(logRotator(numToKeepStr: '30'))
        timeout(time: 60, unit: 'MINUTES')
        // One build per branch at a time, so a build's previous one has always finished.
        // Two builds of main then cannot both find a version unreleased and race to release
        // it (stage Release).
        disableConcurrentBuilds()
    }

    environment {
        UV_NO_PROGRESS = '1'
    }

    stages {
        // The change this build judges, from GATE_BASE to HEAD; scripts/gate decides how much
        // of it to run.
        stage('Change') {
            steps {
                script {
                    def base
                    if (env.CHANGE_TARGET) {
                        // A pull request: everything since it left its target branch, read
                        // by its full ref, since a tag or branch named origin/<target> would
                        // win over the short name (gitrevisions(7)). scripts/release raised
                        // fetches and reads the target alike: change both together.
                        base = sh(returnStdout: true, script: '''
                            git fetch --quiet origin "+refs/heads/$CHANGE_TARGET:refs/remotes/origin/$CHANGE_TARGET"
                            git merge-base HEAD "refs/remotes/origin/$CHANGE_TARGET"
                        ''').trim()
                    } else {
                        // A branch build: since the last successful build. When there is none (a
                        // new job, or the gate newly added) or a force-push removed it, it is
                        // everything a release would ship: since the latest v* release tag on
                        // HEAD's parent, not on HEAD, whose own tag (publish tags main's head)
                        // would leave nothing to judge; else since a commit of the empty tree,
                        // made here and never pushed, so a repo's first release is judged whole,
                        // tests included. A git failure fails the stage rather than read as "no
                        // tag".
                        def previous = env.GIT_PREVIOUS_SUCCESSFUL_COMMIT
                        def kept = previous && sh(returnStatus: true,
                                                  script: 'git cat-file -e "$GIT_PREVIOUS_SUCCESSFUL_COMMIT^{commit}"') == 0
                        base = kept ? previous : sh(returnStdout: true, script: '''
                            git fetch --quiet --tags origin
                            released=
                            if git cat-file -e 'HEAD^1^{commit}' 2>/dev/null; then
                                tags=$(git tag --list 'v[0-9]*' --merged 'HEAD^1')
                                if [ -n "$tags" ]; then
                                    released=$(git describe --tags --abbrev=0 --match 'v[0-9]*' 'HEAD^1')
                                fi
                            fi
                            if [ -n "$released" ]; then
                                # The full ref, as for a pull request's target above.
                                git rev-parse "refs/tags/$released^{commit}"
                            else
                                empty=$(git hash-object -w -t tree /dev/null)
                                git -c user.name=gate -c user.email=gate@localhost -c commit.gpgSign=false \\
                                    commit-tree "$empty" -m empty </dev/null
                            fi
                        ''').trim()
                    }
                    // The base reaches the shell as an environment variable, never as Groovy-built
                    // shell code.
                    env.GATE_BASE = base
                }
            }
        }

        stage('Install') {
            steps {
                sh 'uv sync --frozen'
            }
        }

        stage('Gate') {
            steps {
                script {
                    def status = sh(returnStatus: true, script: 'scripts/gate "$GATE_BASE"')
                    if (status == 1) {
                        error('GATE: ERROR - see quality.md')
                    } else if (status != 0) {
                        error("the gate could not judge the change (exit status ${status})")
                    }
                }
            }
        }

        // A pull request into main must raise the release version over main's, unless it
        // changes only exempt paths (scripts/release's header). After Gate, so a build that
        // fails it has reported its tests and gate first.
        stage('Version') {
            when { changeRequest target: 'main' }
            steps {
                sh 'scripts/release raised "$CHANGE_TARGET"'
            }
        }

        // The repo's own scripts/package, run on a pull request whose change touches a
        // released path, so one that breaks the build fails before it is merged and a change
        // to docs alone builds nothing. On main, Release runs it itself when it releases.
        stage('Package') {
            when { changeRequest() }
            steps {
                sh 'scripts/release package-if-changed "$GATE_BASE"'
            }
        }

        // Releases a merge into main whose version has no release yet, packaging it first;
        // any other merge finds its release there and builds nothing (scripts/release due
        // and publish; due says why it cannot package itself). scripts/package runs outside
        // withCredentials, so no process above it holds the token; it can still reach
        // publish's (scripts/release's header). gh creates the tag on GitHub, so Jenkins needs
        // no git push credentials. The credential is bound on the agent that builds agents'
        // pull requests: it must be a token the agents already hold (the agent-estate README,
        // "Releases").
        stage('Release') {
            when { branch 'main' }
            steps {
                script {
                    def due
                    withCredentials([string(credentialsId: 'GitHub-Agents', variable: 'GH_TOKEN')]) {
                        due = sh(returnStatus: true, script: 'scripts/release due')
                    }
                    if (due == 1) {
                        return
                    } else if (due != 0) {
                        error("scripts/release due failed (exit status ${due})")
                    }
                    if (fileExists('scripts/package')) {
                        sh 'scripts/package'
                    }
                    withCredentials([string(credentialsId: 'GitHub-Agents', variable: 'GH_TOKEN')]) {
                        sh 'scripts/release publish'
                    }
                }
            }
        }
    }

    post {
        always {
            archiveArtifacts artifacts: 'quality.md', allowEmptyArchive: true
            // The JUnit reports of the tests scripts/gate ran, which it leaves at the repo root,
            // shown as the build's test results and never judged: neither the build's result nor
            // a GitHub check (skipPublishingChecks) comes from them, so a failing test leaves the
            // result to the gate. None, as on a change to docs alone, is no error.
            junit allowEmptyResults: true, skipMarkingBuildUnstable: true, skipPublishingChecks: true,
                  testResults: 'test-results.xml'
        }
        // Last, whatever the steps above did, so no build leaves the workspace to the next.
        cleanup {
            cleanWs()
        }
    }
}
