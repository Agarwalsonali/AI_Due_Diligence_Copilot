'use client';

import React, { useState, useRef, useEffect } from 'react';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { UploadCloud, File, X, Loader2 } from 'lucide-react';
import { documentAPI, companyAPI } from '@/lib/api';
import { Company } from '@/types';
import { toast } from 'sonner';
import { notify } from '@/lib/notify';

interface UploadDialogProps {
  /** When omitted, the dialog shows a company picker so it can be used from the global documents page. */
  companyId?: string | number;
  onSuccess?: () => void;
}

const DOC_TYPES = ['10-K', '10-Q', 'Annual Report', 'Earnings', 'Presentation', 'Other'];

export function UploadDialog({ companyId, onSuccess }: UploadDialogProps) {
  const [open, setOpen] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState('');
  const [docType, setDocType] = useState('Other');
  const [filingDate, setFilingDate] = useState('');
  const [uploading, setUploading] = useState(false);
  const [progress, setProgress] = useState(0);
  const [error, setError] = useState('');
  const [companies, setCompanies] = useState<Company[]>([]);
  const [selectedCompany, setSelectedCompany] = useState('');
  const fileInputRef = useRef<HTMLInputElement>(null);

  // The company is preselected when the dialog lives on a company page; on the
  // global documents page we load the list and let the user pick one.
  useEffect(() => {
    if (!open || companyId) return;
    companyAPI.list()
      .then(data => setCompanies(Array.isArray(data) ? data : []))
      .catch(() => toast.error('Failed to load companies'));
  }, [open, companyId]);

  const effectiveCompanyId = companyId ?? (selectedCompany || undefined);

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    if (e.dataTransfer.files?.length) {
      handleFileSelect(e.dataTransfer.files[0]);
    }
  };

  const handleFileSelect = (f: File) => {
    setError('');
    // Validate extension
    const ext = f.name.split('.').pop()?.toLowerCase();
    if (!ext || !['pdf', 'docx', 'txt'].includes(ext)) {
      setError('Only PDF, DOCX, and TXT files are supported.');
      return;
    }
    setFile(f);
    if (!title) setTitle(f.name.replace(/\.[^/.]+$/, ''));
  };

  const handleUpload = async () => {
    if (!file || !effectiveCompanyId) return toast.error('File and company selection required');

    setUploading(true);
    setProgress(10);
    setError('');

    const formData = new FormData();
    formData.append('file', file, file.name);
    formData.append('company_id', String(effectiveCompanyId));
    formData.append('document_type', docType);
    formData.append('title', title || file.name);
    if (filingDate) formData.append('filing_date', filingDate);

    let progressInterval: ReturnType<typeof setInterval> | undefined;
    try {
      progressInterval = setInterval(() => {
        setProgress(p => Math.min(p + 15, 90));
      }, 300);

      await documentAPI.upload(formData);

      setProgress(100);
      notify.success('Document uploaded and processing started', {
        description: `${title || file.name} is queued for processing.`,
        href: '/documents',
      });

      setTimeout(() => {
        setOpen(false);
        reset();
        onSuccess?.();
      }, 500);
    } catch (e: any) {
      const msg = e?.response?.data?.detail || 'Upload failed';
      setError(msg);
      notify.error('Document upload failed', { description: msg });
    } finally {
      if (progressInterval) clearInterval(progressInterval);
      setUploading(false);
    }
  };

  const reset = () => {
    setFile(null);
    setTitle('');
    setDocType('Other');
    setFilingDate('');
    setProgress(0);
    setError('');
    if (!companyId) setSelectedCompany('');
  };

  return (
    <Dialog open={open} onOpenChange={(val) => { setOpen(val); if (!val) reset(); }}>
      <DialogTrigger asChild>
        <Button>
          <UploadCloud className="w-4 h-4 mr-2" /> Upload Document
        </Button>
      </DialogTrigger>
      <DialogContent className="sm:max-w-[550px] pb-0">
        <DialogHeader>
          <DialogTitle>Upload Document</DialogTitle>
        </DialogHeader>

        <div className="mt-4 space-y-4">
          {/* Company picker: only shown when the dialog isn't already scoped to a company */}
          {!companyId && (
            <div className="space-y-1">
              <Label>Company</Label>
              <Select value={selectedCompany} onValueChange={setSelectedCompany}>
                <SelectTrigger><SelectValue placeholder="Select a company..." /></SelectTrigger>
                <SelectContent>
                  {companies.map(c => (
                    <SelectItem key={c.id} value={String(c.id)}>{c.name}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {companies.length === 0 && (
                <p className="text-xs text-muted-foreground">
                  No companies yet. Add one from the Companies page first.
                </p>
              )}
            </div>
          )}

          {/* Drop zone */}
          {!file ? (
            <div
              className="cursor-pointer rounded-lg border-2 border-dashed p-6 text-center transition-colors duration-200 ease-standard hover:border-primary/50 hover:bg-muted/50 sm:p-10"
              onDragOver={e => e.preventDefault()}
              onDrop={handleDrop}
              onClick={() => fileInputRef.current?.click()}
            >
              <UploadCloud className="w-10 h-10 text-muted-foreground mx-auto mb-3" />
              <p className="font-medium mb-1">Click or drag a file to upload</p>
              <p className="text-muted-foreground text-sm">Supports PDF, DOCX, TXT</p>
              <input
                type="file"
                ref={fileInputRef}
                className="hidden"
                accept=".pdf,.docx,.txt"
                onChange={e => e.target.files && handleFileSelect(e.target.files[0])}
              />
            </div>
          ) : (
            <div className="bg-muted/30 border rounded-lg p-4 flex items-center justify-between">
              <div className="flex items-center gap-3">
                <div className="bg-primary/10 p-2 rounded-lg">
                  <File className="w-5 h-5 text-primary" />
                </div>
                <div>
                  <p className="text-sm font-medium line-clamp-1">{file.name}</p>
                  <p className="text-xs text-muted-foreground">{(file.size / 1024 / 1024).toFixed(2)} MB</p>
                </div>
              </div>
              <Button variant="ghost" size="icon" onClick={() => { setFile(null); setError(''); }} className="text-muted-foreground hover:text-destructive">
                <X className="w-4 h-4" />
              </Button>
            </div>
          )}

          {error && <p className="text-sm text-destructive">{error}</p>}

          <div className="space-y-3">
            <div className="space-y-1">
              <Label htmlFor="title">Document Title</Label>
              <Input id="title" value={title} onChange={e => setTitle(e.target.value)} placeholder="Enter a title..." />
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div className="space-y-1">
                <Label>Document Type</Label>
                <Select value={docType} onValueChange={setDocType}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {DOC_TYPES.map(t => <SelectItem key={t} value={t}>{t}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-1">
                <Label htmlFor="date">Filing Date</Label>
                <Input id="date" type="date" value={filingDate} onChange={e => setFilingDate(e.target.value)} />
              </div>
            </div>
          </div>

          {uploading && (
            <div className="space-y-2">
              <div className="flex justify-between text-xs text-muted-foreground">
                <span>Uploading & Processing...</span>
                <span>{progress}%</span>
              </div>
              <div className="w-full bg-muted rounded-full h-2">
                <div className="bg-primary h-2 rounded-full transition-all duration-300" style={{ width: `${progress}%` }} />
              </div>
            </div>
          )}

          {/* Sticky so Cancel/Upload stay reachable while the fields scroll on
              short screens, instead of sitting below the fold. */}
          <div className="sticky bottom-0 -mx-6 flex justify-end gap-2 border-t bg-background px-6 py-3">
            <Button variant="outline" onClick={() => setOpen(false)} disabled={uploading}>
              Cancel
            </Button>
            <Button onClick={handleUpload} disabled={!file || uploading || !title || !effectiveCompanyId}>
              {uploading && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}
              {uploading ? 'Uploading...' : 'Upload'}
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
