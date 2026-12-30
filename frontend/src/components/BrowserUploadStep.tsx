import React, { useState, useCallback } from 'react';
import { useDropzone } from 'react-dropzone';
import { Upload, X, File, CheckCircle, AlertCircle, RefreshCw } from 'lucide-react';
import { cn } from '@/lib/utils';


interface BrowserUploadStepProps {
    groupId: string;
    onUploadComplete: (resultPaths: string[]) => void;
}

interface UploadFile {
    file: File;
    id: string;
    progress: number;
    status: 'pending' | 'uploading' | 'completed' | 'error';
    sessionId?: string;
    stagingPath?: string;
    error?: string;
}

export function BrowserUploadStep({ groupId, onUploadComplete }: BrowserUploadStepProps) {
    const [files, setFiles] = useState<UploadFile[]>([]);

    const [uploading, setUploading] = useState(false);

    const onDrop = useCallback((acceptedFiles: File[]) => {
        const newFiles = acceptedFiles.map(file => ({
            file,
            id: Math.random().toString(36).substring(7),
            progress: 0,
            status: 'pending' as const
        }));
        setFiles(prev => [...prev, ...newFiles]);
    }, []);

    const { getRootProps, getInputProps, isDragActive } = useDropzone({ onDrop });

    const uploadFile = async (fileObj: UploadFile) => {
        try {
            setFiles(prev => prev.map(f => f.id === fileObj.id ? { ...f, status: 'uploading' } : f));

            let token: string | null = null;
            try {
                token = typeof localStorage !== 'undefined' && typeof localStorage.getItem === 'function'
                    ? localStorage.getItem('token')
                    : null;
            } catch {
                token = null;
            }

            // Get CSRF Token
            let csrfToken = '';
            try {
                const csrfRes = await fetch('/api/csrf-token', { credentials: 'include' });
                if (!csrfRes.ok) {
                    throw new Error(`Failed to acquire CSRF token (HTTP ${csrfRes.status})`);
                }
                const csrfData = await csrfRes.json();
                csrfToken = csrfData.csrf_token || csrfData.data?.csrf_token || '';
                if (!csrfToken) {
                    throw new Error('CSRF token missing from server response');
                }
            } catch (e) {
                throw new Error(e instanceof Error ? e.message : 'Failed to acquire CSRF token');
            }

            // Construct headers helper
            const getHeaders = (contentType?: string) => {
                const h: Record<string, string> = {};
                if (contentType) h['Content-Type'] = contentType;
                if (token) h['Authorization'] = `Bearer ${token}`;
                if (csrfToken) h['X-CSRFToken'] = csrfToken;
                return h;
            };

            // 1. Create Session (matches backend /api/uploads/session total_size field)
            const sessionRes = await fetch('/api/uploads/session', {
                method: 'POST',
                credentials: 'include',
                headers: getHeaders('application/json'),
                body: JSON.stringify({
                    filename: fileObj.file.name,
                    total_size: fileObj.file.size,
                    total_chunks: Math.max(1, Math.ceil(fileObj.file.size / (10 * 1024 * 1024))),
                    group_id: groupId
                })
            });

            if (sessionRes.status === 405) throw new Error("API Method Not Allowed (405). Check backend permissions/routes.");
            if (sessionRes.status === 401) throw new Error("Unauthorized");
            if (!sessionRes.ok) {
                const errBody = await sessionRes.json().catch(() => null);
                throw new Error(errBody?.error?.message || errBody?.error || `Failed to create upload session (${sessionRes.status})`);
            }

            const sessionData = await sessionRes.json();
            if (!sessionData.success) throw new Error(sessionData.error?.message || sessionData.error || 'Failed to create upload session');
            const sessionId = sessionData.data?.session_id;
            if (!sessionId) throw new Error('Upload session ID missing from server response');

            // 2. Upload Chunks using byte offsets matching backend /api/uploads/chunk/<id>
            const CHUNK_SIZE = 10 * 1024 * 1024; // 10MB
            const totalChunks = Math.max(1, Math.ceil(fileObj.file.size / CHUNK_SIZE));

            for (let i = 0; i < totalChunks; i++) {
                const start = i * CHUNK_SIZE;
                const end = Math.min(start + CHUNK_SIZE, fileObj.file.size);
                const chunk = fileObj.file.slice(start, end);

                const formData = new FormData();
                formData.append('chunk', chunk);
                formData.append('offset', String(start));

                const chunkRes = await fetch(`/api/uploads/chunk/${sessionId}`, {
                    method: 'POST',
                    credentials: 'include',
                    headers: getHeaders(), // No Content-Type for FormData (browser sets it)
                    body: formData
                });

                if (!chunkRes.ok) {
                    const errBody = await chunkRes.json().catch(() => null);
                    const msg = errBody?.error?.message || errBody?.error || chunkRes.statusText;
                    throw new Error(`Chunk upload failed: ${msg}`);
                }

                // Update progress
                const progress = Math.round(((i + 1) / totalChunks) * 100);
                setFiles(prev => prev.map(f => f.id === fileObj.id ? { ...f, progress } : f));
            }

            // 3. Finalize
            const finalizeRes = await fetch(`/api/uploads/finalize/${sessionId}`, {
                method: 'POST',
                credentials: 'include',
                headers: getHeaders('application/json'),
                body: JSON.stringify({ expected_checksum: '' })
            });
            const finalizeData = await finalizeRes.json().catch(() => null);

            if (!finalizeRes.ok || !finalizeData?.success) {
                const errMsg = finalizeData?.error?.message || finalizeData?.error || `Upload finalization failed (${finalizeRes.status})`;
                throw new Error(typeof errMsg === 'string' ? errMsg : 'Upload finalization failed');
            }

            const stagingPath = finalizeData.data?.staging_path;
            if (!stagingPath) {
                throw new Error('Server did not return a staging path after upload finalization');
            }

            setFiles(prev => prev.map(f => f.id === fileObj.id ? { ...f, status: 'completed', sessionId, stagingPath, progress: 100 } : f));
            return stagingPath;

        } catch (e: unknown) {
            console.error(e);
            const message = e instanceof Error ? e.message : String(e);
            setFiles(prev => prev.map(f => f.id === fileObj.id ? { ...f, status: 'error', error: message } : f));
            return null;
        }
    };

    const startUploads = async (retryFiles?: UploadFile[]) => {
        setUploading(true);
        const completedPaths: string[] = [];
        let allSucceeded = true;

        const filesToProcess = retryFiles || files;

        if (retryFiles) {
            for (const f of files) {
                if (f.status === 'completed' && f.stagingPath) {
                    completedPaths.push(f.stagingPath);
                }
            }
        }

        for (const file of filesToProcess) {
            if (file.status === 'completed') {
                if (file.stagingPath) completedPaths.push(file.stagingPath);
                continue;
            }

            if (file.status === 'pending' || file.status === 'error') {
                const uploadedPath = await uploadFile(file);
                if (uploadedPath) {
                    completedPaths.push(uploadedPath);
                } else {
                    allSucceeded = false;
                }
            }
        }

        setUploading(false);

        if (allSucceeded && completedPaths.length === files.length && completedPaths.length > 0) {
            onUploadComplete(completedPaths);
        }
    };

    const handleRetryFailed = () => {
        const failedFiles = files.filter(f => f.status === 'error');
        startUploads(failedFiles);
    };

    const removeFile = (id: string) => {
        if (uploading) return;
        setFiles(prev => prev.filter(f => f.id !== id));
    };

    // Protection against accidental navigation
    React.useEffect(() => {
        const handleBeforeUnload = (e: BeforeUnloadEvent) => {
            if (uploading) {
                e.preventDefault();
                e.returnValue = ''; // Chrome requires returnValue to be set
            }
        };

        window.addEventListener('beforeunload', handleBeforeUnload);
        return () => window.removeEventListener('beforeunload', handleBeforeUnload);
    }, [uploading]);

    return (
        <div className="space-y-4">
            <div
                {...getRootProps()}
                data-testid="upload-drop-zone"
                className={cn(
                    "border-2 border-dashed rounded-lg p-8 text-center cursor-pointer transition-colors",
                    isDragActive ? "border-primary bg-primary/5" : "border-[#27272a] hover:border-primary/50 hover:bg-[#18181b]",
                    uploading && "opacity-50 pointer-events-none"
                )}
            >
                <input {...getInputProps()} data-testid="file-upload-input" />
                <Upload className="mx-auto h-12 w-12 text-[#a1a1aa] mb-4" />
                <p className="text-sm text-white font-medium">Drag & drop files here, or click to select</p>
                <p className="text-xs text-[#a1a1aa] mt-2">Supports any file type. Large files will be chunked.</p>
            </div>

            {files.length > 0 && (
                <div className="space-y-2">
                    {files.map(file => (
                        <div key={file.id} className="bg-[#18181b] rounded-md p-3 flex items-center gap-3 border border-[#27272a]">
                            <File className="h-5 w-5 text-primary shrink-0" />
                            <div className="flex-1 min-w-0">
                                <div className="flex items-center justify-between mb-1">
                                    <p className="text-xs font-medium text-white truncate">{file.file.name}</p>
                                    <span className={cn(
                                        "text-[10px] uppercase font-bold",
                                        file.status === 'completed' ? "text-green-500" :
                                            file.status === 'error' ? "text-red-500" :
                                                file.status === 'uploading' ? "text-primary" : "text-[#a1a1aa]"
                                    )}>
                                        {file.status === 'error' ? 'Failed' : file.status === 'completed' ? 'Done' : `${file.progress}%`}
                                    </span>
                                </div>
                                <div className="h-1 w-full bg-[#27272a] rounded-full overflow-hidden">
                                    <div
                                        className={cn(
                                            "h-full transition-all duration-300",
                                            file.status === 'completed' ? "bg-green-500" :
                                                file.status === 'error' ? "bg-red-500" :
                                                    "bg-primary"
                                        )}
                                        style={{ width: `${file.progress}%` }}
                                    />
                                </div>
                                {file.status === 'error' && file.error && (
                                    <p role="alert" className="text-[11px] text-red-400 mt-1 break-words">
                                        {file.error}
                                    </p>
                                )}
                            </div>
                            {!uploading && file.status !== 'completed' && (
                                <button
                                    onClick={(e) => { e.stopPropagation(); removeFile(file.id); }}
                                    className="p-1 hover:bg-[#27272a] rounded-md text-[#a1a1aa] hover:text-white"
                                >
                                    <X className="h-4 w-4" />
                                </button>
                            )}
                            {file.status === 'completed' && <CheckCircle className="h-4 w-4 text-green-500" />}
                            {file.status === 'error' && <AlertCircle className="h-4 w-4 text-red-500" />}
                        </div>
                    ))}
                </div>
            )}

            <div className="flex justify-end pt-4">
                <button
                    onClick={() => startUploads()}
                    disabled={uploading || files.length === 0 || files.every(f => f.status === 'completed')}
                    data-testid="upload-button"
                    className="flex items-center gap-2 bg-primary text-black px-4 py-2 rounded-md text-xs font-bold uppercase disabled:opacity-50 disabled:cursor-not-allowed hover:bg-primary/90 transition-colors"
                >
                    {uploading && <RefreshCw className="h-4 w-4 animate-spin" />}
                    {uploading ? 'Uploading...' : 'Upload Files'}
                </button>

                {files.some(f => f.status === 'error') && !uploading && (
                    <button
                        onClick={handleRetryFailed}
                        className="flex items-center gap-2 bg-red-500/10 border border-red-500/50 text-red-500 hover:bg-red-500/20 px-4 py-2 rounded-md text-xs font-bold uppercase transition-colors"
                    >
                        <RefreshCw className="h-4 w-4" />
                        Retry Failed
                    </button>
                )}
            </div>
        </div>
    );
}

export default BrowserUploadStep;
