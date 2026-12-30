def runBrand(String fixedScope) {
  def productionTelegramScopes = [
    'beeline',
    'mega',
    'mts',
    'providerdom',
    'rtk',
    't2',
    'mts_gpon_ab',
    'mts_home_online_ab',
  ] as Set
  def telegramCredId = productionTelegramScopes.contains(fixedScope)
    ? 'telegram_proxy_global_test'
    : 'tg_proxy_creds_survarius'

  timestamps {
      def testFailure = null
      def testFile = "scenarios/${fixedScope}.py"
      def trackThemes = fixedScope in ['mts_gpon_ab', 'mts_home_online_ab', 'beeline']
      def themeEnv = trackThemes ? [
        'THEME_DIR=/var/lib/jenkins/shared/big_land_test_2/theme-coverage',
        "THEME_RETRIES=${params.THEME_RETRIES ?: '1'}"
      ] : []

      def checkReserve = fixedScope in ['rtk', 'beeline', 'mts', 'mts_gpon_ab', 'mts_home_online_ab']
      def reserveEnv = checkReserve ? ['THANKS_RESERVE_DIR=/var/lib/jenkins/shared/big_land_test_2/reserve-phone'] : []
      def targetEnv = (trackThemes || checkReserve) ? ['TEST_ENV=prod'] : []

      withCredentials([
        string(credentialsId: 'browser_proxy_creds', variable: 'BROWSER_PROXY'),
        string(credentialsId: 'telegram_proxy_url', variable: 'TELEGRAM_PROXY_URL'),
        string(credentialsId: 'telegram_proxy_auth_secret', variable: 'TELEGRAM_PROXY_AUTH_SECRET'),
        string(credentialsId: telegramCredId, variable: 'TELEGRAM_PROXY_CREDS'),
      ]) {
        withEnv(themeEnv + targetEnv + reserveEnv + [
          "RUN_MODE=brand-oriented",
          "BRAND_SCOPE=${fixedScope}",
          "PROVIDER_SCOPE=${fixedScope}",
          // Summary is independent per build; do not accumulate results between runs.
          "NOTIFY_MODE=run",
          "PYTHONUNBUFFERED=1",
          "PW_VIDEO_DIR=artifacts/videos",
          "ALERT_STATE_FILE=/var/lib/jenkins/shared/big_land_test_2/alert_${fixedScope}.json",
          "PLAYWRIGHT_BROWSERS_PATH=/var/lib/jenkins/cache/ms-playwright",
          "PIP_CACHE_DIR=/var/lib/jenkins/cache/pip",
          "VENV_DIR=/var/lib/jenkins/cache/big_land_test_2/venv_${fixedScope}",
        ]) {
          try {
            stage('Checkout') {
              checkout scm
            }

            stage('Prepare Python') {
              sh '''
                set -e
                mkdir -p "${PIP_CACHE_DIR}" "${PLAYWRIGHT_BROWSERS_PATH}" "$(dirname "${VENV_DIR}")"
                if [ ! -x "${VENV_DIR}/bin/python" ]; then
                  python3 -m venv "${VENV_DIR}"
                fi
                "${VENV_DIR}/bin/python" -m pip install \
                  --cache-dir "${PIP_CACHE_DIR}" \
                  --prefer-binary \
                  -r requirements.txt
                "${VENV_DIR}/bin/python" -m playwright install chromium
              '''
            }

            stage("Run ${fixedScope}") {
              sh """
                set -e
                rm -rf allure-results allure-results-* || true
                mkdir -p allure-results
                "${VENV_DIR}/bin/python" -m pytest ${testFile} \\
                  --alluredir=allure-results \\
                  --timeout=600 -s \\
                  --service-mode=all \\
                  --browser=chromium \\
                  --blocking-profile=none \\
                  --run-mode=brand-oriented \\
                  --brand-scope=${fixedScope}
              """
            }
          } catch (err) {
            testFailure = err
            currentBuild.result = 'FAILURE'
          } finally {
            stage('Allure and notifications') {
              if (trackThemes) {
                catchError(buildResult: 'FAILURE', stageResult: 'FAILURE') {
                  sh '''
                    set -e
                    mkdir -p artifacts/theme-coverage
                    rm -f artifacts/theme-coverage/daily.json artifacts/theme-coverage/daily.txt
                    "${VENV_DIR}/bin/python" -m scenarios.theme_coverage
                  '''
                  archiveArtifacts artifacts: 'artifacts/theme-coverage/daily.*', allowEmptyArchive: false
                }
              }
              sh '''
                set +e
                mkdir -p allure-results
                export ALLURE_RESULTS_DIR="allure-results"
                export RUN_URL="${BUILD_URL}"
                export ALLURE_URL="${BUILD_URL}allure/"
                export TELEGRAM_ALERT_EVENTS_FILE="telegram_alert_events.jsonl"
                "${VENV_DIR}/bin/python" notify_from_allure.py || true
                if [ -s telegram_alert_message.txt ] && [ "$(cat telegram_alert_should_send.txt 2>/dev/null | tr -d '[:space:]')" = "1" ]; then
                  "${VENV_DIR}/bin/python" - <<'PY'
from pathlib import Path
from notification_transport import send_telegram_alert
text = Path("telegram_alert_message.txt").read_text(encoding="utf-8").strip()
if text:
    send_telegram_alert(text, alert_type="step")
PY
                fi
                if [ -s telegram_message.txt ] && [ "$(cat telegram_should_send.txt 2>/dev/null | tr -d '[:space:]')" = "1" ]; then
                  "${VENV_DIR}/bin/python" - <<'PY'
from pathlib import Path
from notification_transport import send_telegram_alert
text = Path("telegram_message.txt").read_text(encoding="utf-8").strip()
if text:
    send_telegram_alert(text, alert_type="summary")
PY
                fi
              '''
              try {
                allure includeProperties: false, jdk: '', results: [[path: 'allure-results']]
              } catch (ignored) {
                echo 'Allure publish skipped.'
              }
              archiveArtifacts artifacts: 'allure-results/**, artifacts/videos/**, telegram_message.txt, telegram_should_send.txt, telegram_alert_message.txt, telegram_alert_should_send.txt', allowEmptyArchive: true
              sh '''
                set +e
                purge_every=4
                if ! [ "${BUILD_NUMBER}" -ge 1 ] 2>/dev/null; then
                  echo "[PURGE] BUILD_NUMBER is not numeric, skip."
                  exit 0
                fi
                if [ $(( BUILD_NUMBER % purge_every )) -ne 0 ]; then
                  echo "[PURGE] Skip: build #${BUILD_NUMBER}; cleanup runs every ${purge_every}-th build."
                  exit 0
                fi
                if [ -z "${JENKINS_HOME}" ] || [ -z "${JOB_NAME}" ]; then
                  echo "[PURGE] JENKINS_HOME or JOB_NAME is empty, skip."
                  exit 0
                fi

                job_path="$(printf '%s' "${JOB_NAME}" | sed 's#/#/jobs/#g')"
                builds_dir="${JENKINS_HOME}/jobs/${job_path}/builds"
                if [ ! -d "${builds_dir}" ]; then
                  echo "[PURGE] Builds dir not found: ${builds_dir}"
                  exit 0
                fi

                echo "[PURGE] Removing archived artifacts and Allure reports from previous builds."
                find "${builds_dir}" -mindepth 2 -maxdepth 2 -type d -name archive \\
                  ! -path "${builds_dir}/${BUILD_NUMBER}/*" \\
                  -print -exec rm -rf {} +
                find "${builds_dir}" -mindepth 2 -maxdepth 2 -type d -name allure-report \\
                  ! -path "${builds_dir}/${BUILD_NUMBER}/*" \\
                  -print -exec rm -rf {} +
                echo "[PURGE] Done for ${JOB_NAME}, build #${BUILD_NUMBER}."
              '''
            }
          }
        }
      }
      if (testFailure != null) {
        throw testFailure
      }
  }
}

return this
