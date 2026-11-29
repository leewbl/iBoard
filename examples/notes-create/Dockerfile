ARG BROWSER_BASE
FROM ${BROWSER_BASE}
COPY playwright-core /opt/notes-playwright-core
ENV NOTES_PLAYWRIGHT=/opt/notes-playwright-core
ARG CHROMIUM_PATH
ENV PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH=${CHROMIUM_PATH}
COPY revision.txt /opt/notes-revision
COPY app/ /app/
