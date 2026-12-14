'use client';

import React, { useEffect, useRef, useState } from 'react';
import { Button, Chip, CircularProgress, Stack, Tooltip } from '@mui/material';
import AutoFixHighIcon from '@mui/icons-material/AutoFixHigh';
import { useGetResumeParsedQuery, useReparseResumeMutation } from '@/store/api/profilesApi';

const isPending = (s?: string | null) => s === 'PENDING' || s === 'PARSING';

/**
 * Parse status for one résumé. It polls this résumé's own endpoint (not the
 * whole profile) and only while parsing is in progress, so the profile form's
 * unsaved edits are never reset by a background refetch.
 */
export default function ResumeParseStatus({ resumeId, initialStatus, autoOpen, onReview }: {
  resumeId: string;
  initialStatus?: string | null;
  autoOpen?: boolean;          // open the review dialog as soon as parsing finishes
  onReview: (resumeId: string) => void;
}) {
  const [reparse, { isLoading: isRequeueing }] = useReparseResumeMutation();
  const [polling, setPolling] = useState(isPending(initialStatus) || !!autoOpen);
  const [active, setActive] = useState(!!initialStatus || !!autoOpen);

  const { data } = useGetResumeParsedQuery(resumeId, { skip: !active, pollingInterval: polling ? 3000 : 0 });
  const status = data?.status ?? initialStatus ?? 'NOT_PARSED';

  useEffect(() => {
    if (data && !isPending(data.status)) setPolling(false);
  }, [data]);

  const opened = useRef(false);
  useEffect(() => {
    if (autoOpen && status === 'DONE' && !opened.current) {
      opened.current = true;
      onReview(resumeId);
    }
  }, [autoOpen, status, resumeId, onReview]);

  const startParse = async () => {
    await reparse(resumeId);
    setActive(true);
    setPolling(true);
  };

  if (isPending(status) || (polling && !data)) {
    return <Chip size="small" icon={<CircularProgress size={12} />} label="Reading résumé…" variant="outlined" />;
  }
  if (status === 'DONE') {
    return (
      <Button size="small" variant="text" startIcon={<AutoFixHighIcon />} onClick={() => onReview(resumeId)} sx={{ fontWeight: 700 }}>
        Review &amp; autofill
      </Button>
    );
  }
  if (status === 'NO_TEXT' || status === 'FAILED') {
    return (
      <Stack direction="row" spacing={1} alignItems="center">
        <Tooltip title={status === 'NO_TEXT'
          ? 'This PDF has no selectable text (a scanned image), so it cannot be read automatically.'
          : `Could not read this file (${data?.error ?? 'error'}).`}>
          <Chip size="small" color="warning" variant="outlined" label={status === 'NO_TEXT' ? 'Scanned PDF' : "Couldn't read"} />
        </Tooltip>
        {status === 'FAILED' && <Button size="small" disabled={isRequeueing} onClick={startParse}>Retry</Button>}
      </Stack>
    );
  }
  return (
    <Button size="small" disabled={isRequeueing} startIcon={<AutoFixHighIcon />} onClick={startParse}>
      Read résumé
    </Button>
  );
}
