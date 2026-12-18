
import csv
import io
import logging

from backend.smartsheet import SmartsheetError


logger = logging.getLogger(__name__)

JOB_NAME_COLUMN = 'Job Name-EA'
JOB_STATUS_COLUMN = 'Job Status-EA'

CSV_COLUMNS = ('Job Name', 'Job Status')


class JobsRefresher:

    def __init__(self, storage, client, jobs_sheet_id, jobs_blob):
        self.storage = storage
        self.client = client
        self.jobs_sheet_id = str(jobs_sheet_id or '').strip()
        self.jobs_blob = str(jobs_blob or '').strip()

        if (
            not self.jobs_sheet_id.isdigit()
            or int(self.jobs_sheet_id) <= 0
        ):
            raise SmartsheetError(
                'SMARTSHEET_JOBS_LIST_SHEET_ID must be a valid sheet ID.'
            )

        if not self.jobs_blob:
            raise ValueError(
                'ACTIVE_EAGLE_JOBS_CSV_BLOB is not configured.'
            )

    def run(self):

        # Step 1: Retrieve column definitions
        columns = self.client.get_columns(self.jobs_sheet_id)

        column_map = {
            column['title']: column['id']
            for column in columns
        }

        required_columns = (
            JOB_NAME_COLUMN,
            JOB_STATUS_COLUMN,
        )

        missing = [
            name for name in required_columns
            if name not in column_map
        ]

        if missing:
            raise SmartsheetError(
                f'Jobs sheet is missing columns: {", ".join(missing)}.'
            )

        # Step 2: Retrieve only the required columns
        rows = self.client.get_sheet_rows(
            self.jobs_sheet_id,
            [
                column_map[JOB_NAME_COLUMN],
                column_map[JOB_STATUS_COLUMN],
            ],
        )

        # Step 3: Filter active jobs
        active_jobs = []

        for row in rows:
            cells = {
                cell['columnId']: cell.get('value')
                for cell in row['cells']
            }

            job_name = cells.get(column_map[JOB_NAME_COLUMN])
            job_status = cells.get(column_map[JOB_STATUS_COLUMN])

            job_name = (
                str(job_name).strip()
                if job_name is not None
                else ''
            )

            job_status = (
                str(job_status).strip().upper()
                if job_status is not None
                else ''
            )

            if job_name.upper() in ('', 'NA', 'N/A'):
                continue

            if job_status != 'A':
                continue

            active_jobs.append({
                'Job Name': job_name,
                'Job Status': job_status,
            })

        # Step 4: Generate the CSV in memory
        buffer = io.StringIO(newline='')

        writer = csv.DictWriter(
            buffer,
            fieldnames=CSV_COLUMNS,
        )

        writer.writeheader()
        writer.writerows(active_jobs)

        # Step 5: Replace the existing Azure CSV
        self.storage.write_text(
            self.jobs_blob,
            buffer.getvalue(),
            encoding='utf-8-sig',
            content_type='text/csv; charset=utf-8',
            overwrite=True,
        )

        logger.info(
            'Eagle jobs refresh completed: %s active jobs from %s rows.',
            len(active_jobs),
            len(rows),
        )

        # Step 6: Return execution results
        return {
            'status': 'success',
            'message': 'Eagle jobs refresh completed.',
            'total_rows_processed': len(rows),
            'active_jobs': len(active_jobs),
            'rows_excluded': len(rows) - len(active_jobs),
            'csv_updated': True,
            'blob_name': self.jobs_blob,
        }
