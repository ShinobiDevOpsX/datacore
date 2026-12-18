// ============================================================
// DATACORE: CHECKS AND IMAGES (Phase 14d, D-108, D-112)
//
// A Multibranch Pipeline job on this repository runs this file for every
// branch and pull request (Jenkins reports the result to GitHub itself).
// One build at a time: the checks start whole stacks (Docker networks,
// host ports, image tags) on the Jenkins host, so two must never overlap.
//
// Every build runs deployment/scripts/ci.sh test inside the CI runner
// image (deployment/ci/Dockerfile): unit and integration tests, the dev
// stack, the production smoke test (backup, restore and deploy included)
// and the secret, dependency and image scans. A build of main that
// passes pushes ghcr.io/shinobidevopsx/datacore-{backend,frontend,backup}
// as sha-<commit>; that tag is never overwritten. Deploying is
// Jenkinsfile.deploy, by hand, with approval. Setup: deployment/ci/README.md.
// ============================================================

// ---- Settings (change these in a fork) ----------------------
// Registry login for pushing: a Username with password credential
// (GitHub user and a token with write:packages).
def REGISTRY = 'https://ghcr.io'
def REGISTRY_CREDENTIALS = 'ghcr-push'
def IMAGE_PREFIX = 'ghcr.io/shinobidevopsx/datacore-'
def IMAGES = ['backend', 'frontend', 'backup']
// Only builds of these branches push images.
def PUSH_BRANCHES = ['main']
// Pull requests are built only when opened by these GitHub users (KI-147): a build runs
// the pull request's own scripts with the host's Docker, on the host that holds the push
// and deploy credentials. Others' pull requests stop before anything of theirs runs; a
// trusted person can push the change to a branch of their own to have it built.
// Keep the Multibranch job's "Trust" setting at "From users with Admin or Write
// permission", so an untrusted pull request can't edit this list for its own build.
def TRUSTED_PR_AUTHORS = ['ShinobiDevOpsX']
// --------------------------------------------------------------

pipeline {
    agent any

    options {
        timestamps()
        // The full suite takes about 15 minutes on an idle host.
        timeout(time: 60, unit: 'MINUTES')
        buildDiscarder(logRotator(numToKeepStr: '50'))
        disableConcurrentBuilds()
    }

    stages {
        stage('Check who opened it') {
            when { expression { env.CHANGE_ID != null } }
            steps {
                script {
                    if (!TRUSTED_PR_AUTHORS.contains(env.CHANGE_AUTHOR)) {
                        error("Pull request by ${env.CHANGE_AUTHOR} is not built automatically: only pull requests from the people in TRUSTED_PR_AUTHORS are (KI-147).")
                    }
                }
            }
        }

        stage('Prepare runner') {
            steps {
                script {
                    env.CI_SHA = sh(script: 'git rev-parse HEAD', returnStdout: true).trim()
                    if (!(env.CI_SHA ==~ /^[0-9a-f]{40}$/)) { error('Unexpected commit id') }
                    // When Jenkins itself runs in a container on the host's Docker, the
                    // scripts' bind mounts resolve on the host: run them at the workspace's
                    // path there (from Jenkins' own mounts). On a plain host it is the same path.
                    env.HOST_WS = env.WORKSPACE
                    String home = sh(returnStdout: true, script: '''
                        [ -f /.dockerenv ] || exit 0
                        docker inspect "$(hostname)" --format '{{range .Mounts}}{{if eq .Destination "'"$JENKINS_HOME"'"}}{{.Source}}{{end}}{{end}}' 2>/dev/null || true
                    ''').trim()
                    if (home) {
                        if (!env.WORKSPACE.startsWith(env.JENKINS_HOME + '/')) {
                            error('Could not map the workspace to a path on the Docker host')
                        }
                        env.HOST_WS = home + env.WORKSPACE.substring(env.JENKINS_HOME.length())
                    }
                    env.RUNNER = "datacore-ci-runner:${env.BUILD_TAG.replaceAll('[^A-Za-z0-9_.-]', '-').take(100)}"
                    sh 'docker build -q -t "$RUNNER" deployment/ci >/dev/null'
                }
            }
        }

        stage('Test') {
            steps {
                script { runner('deployment/scripts/ci.sh test') }
            }
        }

        stage('Build and push images') {
            when { expression { env.CHANGE_ID == null && PUSH_BRANCHES.contains(env.BRANCH_NAME) } }
            steps {
                script {
                    env.IMAGE_TAG = "sha-${env.CI_SHA}"
                    withDockerRegistry([credentialsId: REGISTRY_CREDENTIALS, url: REGISTRY]) {
                        if (allPushed(IMAGE_PREFIX, IMAGES)) {
                            echo "${env.IMAGE_TAG} is already in the registry; tags are never overwritten."
                            return
                        }
                        runner("env DATACORE_IMAGE_PREFIX='${IMAGE_PREFIX}' deployment/scripts/ci.sh images '${env.IMAGE_TAG}'")
                        for (String name : IMAGES) {
                            sh "docker push -q '${IMAGE_PREFIX}${name}:${env.IMAGE_TAG}'"
                        }
                    }
                    echo "Pushed ${env.IMAGE_TAG}. Deploy with the deploy job, IMAGE_TAG=${env.IMAGE_TAG}."
                }
            }
        }
    }

    post {
        always {
            script {
                withEnv(["PREFIX=${IMAGE_PREFIX}"]) {
                    sh '''
                        [ -n "${RUNNER:-}" ] && docker rmi -f "$RUNNER" >/dev/null 2>&1 || true
                        [ -n "${IMAGE_TAG:-}" ] && for n in backend frontend backup; do
                            docker rmi "${PREFIX}$n:$IMAGE_TAG" >/dev/null 2>&1 || true; done
                        true
                    '''
                }
                deleteDir()
            }
        }
    }
}

/** Runs a command in the CI runner: host Docker, host network, workspace at its host path. */
void runner(String command) {
    sh """
        docker run --rm --network host \\
          -v /var/run/docker.sock:/var/run/docker.sock \\
          -v "\$HOST_WS:\$HOST_WS" -w "\$HOST_WS" \\
          -e DATACORE_CI_ID="jenkins${env.BUILD_NUMBER}" \\
          "\$RUNNER" ${command}
    """
}

boolean allPushed(String prefix, List images) {
    for (String name : images) {
        int rc = sh(returnStatus: true, script: "timeout 60 docker buildx imagetools inspect '${prefix}${name}:${env.IMAGE_TAG}' >/dev/null 2>&1")
        if (rc != 0) { return false }
    }
    return true
}
