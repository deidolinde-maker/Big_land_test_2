def runChecks(String suite, String group) {
    def root = "reports/${suite}/${env.BUILD_NUMBER}"
    def passed = false
    withEnv(["CHECK_SUITE=${suite}", "CHECK_GROUP=${group}", "REPORT_ROOT=${root}",
             "LANDING_ENV=prod", "PLAYWRIGHT_BROWSERS_PATH=/var/lib/jenkins/cache/ms-playwright",
             "VENV_DIR=/var/lib/jenkins/cache/big_land_test_2/venv_${suite}"]) {
        try {
            stage('Python') {
                sh '''
                    set -eu
                    if [ ! -x "$VENV_DIR/bin/python" ]; then python3 -m venv "$VENV_DIR"; fi
                    "$VENV_DIR/bin/python" -m pip install --prefer-binary -r requirements.txt
                    "$VENV_DIR/bin/python" -m playwright install chromium
                '''
            }
            stage("Run ${suite}") {
                timeout(time: 60, unit: 'MINUTES') {
                    withCredentials([string(credentialsId: 'browser_proxy_creds', variable: 'BROWSER_PROXY')]) {
                        sh '''
                            "$VENV_DIR/bin/python" -m landing_checks.run "$CHECK_SUITE" \
                                --group "$CHECK_GROUP" --output "$REPORT_ROOT"
                        '''
                    }
                }
                passed = true
            }
        } finally {
            stage('Reports') {
                catchError(buildResult: 'FAILURE', stageResult: 'FAILURE') {
                    junit testResults: "${root}/*/junit.xml", allowEmptyResults: false
                }
                catchError(buildResult: 'FAILURE', stageResult: 'FAILURE') {
                    sh '''
                        set -eu
                        mkdir -p "$REPORT_ROOT/combined"
                        for dir in "$REPORT_ROOT"/*/allure; do
                            if [ -d "$dir" ]; then cp -R "$dir/." "$REPORT_ROOT/combined/"; fi
                        done
                    '''
                    allure includeProperties: false, jdk: '', results: [[path: "${root}/combined"]]
                }
                archiveArtifacts artifacts: "${root}/*/junit.xml,${root}/*/allure/**", allowEmptyArchive: true
            }
            stage('Notify') {
                def result = passed && currentBuild.currentResult == 'SUCCESS' ? 'SUCCESS' : 'FAILURE'
                def last = currentBuild.previousBuild?.result
                withEnv(["CHECK_RESULT=${result}", "LAST_FAILED=${last in ['FAILURE', 'UNSTABLE']}"]) {
                    withCredentials([
                        string(credentialsId: 'telegram_proxy_url', variable: 'TELEGRAM_PROXY_URL'),
                        string(credentialsId: 'telegram_proxy_auth_secret', variable: 'TELEGRAM_PROXY_AUTH_SECRET'),
                        string(credentialsId: 'telegram_proxy_global_test', variable: 'TELEGRAM_PROXY_CREDS')
                    ]) {
                        sh '"$VENV_DIR/bin/python" -m landing_checks.notify'
                    }
                }
            }
        }
    }
}

return this
