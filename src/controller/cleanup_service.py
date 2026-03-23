"""
Cleanup Service
===============
Handles cleanup of temporary files and uploaded attachments.

Implements cleanup on logout and other maintenance tasks.
"""

from pathlib import Path
from typing import Dict, List, Optional
import shutil
from datetime import datetime

from src.config import Config
from src.config import BASE_DIR
from src.controller.logger_service import LoggerService


class CleanupService:
    """Service for cleaning up temporary and uploaded files."""
    
    def __init__(self):
        """Initialize cleanup service."""
        self.logger = LoggerService()
        self.uploaded_files_folder = BASE_DIR / "uploaded_files"
        self.temp_uploads_folder = BASE_DIR / "temp" / "uploads"
    
    def clear_uploaded_files(self) -> Dict[str, int]:
        """
        Clear all files from uploaded_files folder.
        
        Returns:
            Dict with counts of files and folders cleared
        """
        deleted_files = 0
        deleted_folders = 0
        
        try:
            if self.uploaded_files_folder.exists():
                for item in self.uploaded_files_folder.iterdir():
                    try:
                        if item.is_file() and item.name != '.gitkeep':
                            item.unlink()
                            deleted_files += 1
                            self.logger.debug(f"Deleted file: {item.name}")
                        elif item.is_dir():
                            shutil.rmtree(item)
                            deleted_folders += 1
                            self.logger.debug(f"Deleted folder: {item.name}")
                    except Exception as e:
                        self.logger.warning(f"Failed to delete {item}: {str(e)}")
                
                self.logger.info(f"Cleared uploaded_files: {deleted_files} files, {deleted_folders} folders")
            else:
                self.logger.debug("uploaded_files folder does not exist")
        
        except Exception as e:
            self.logger.error(f"Error clearing uploaded_files: {str(e)}")
        
        return {"files": deleted_files, "folders": deleted_folders}
    
    def clear_temp_uploads(self, keep_recent_hours: Optional[int] = None) -> Dict[str, int]:
        """
        Clear files from temp/uploads folder.
        
        Args:
            keep_recent_hours: If specified, only delete files older than this many hours
        
        Returns:
            Dict with counts of files and folders cleared
        """
        deleted_files = 0
        deleted_folders = 0
        
        try:
            if self.temp_uploads_folder.exists():
                now = datetime.now()
                
                for item in self.temp_uploads_folder.iterdir():
                    try:
                        # Check age if keep_recent_hours is specified
                        if keep_recent_hours is not None:
                            file_modified = datetime.fromtimestamp(item.stat().st_mtime)
                            age_hours = (now - file_modified).total_seconds() / 3600
                            
                            if age_hours < keep_recent_hours:
                                continue  # Skip recent files
                        
                        if item.is_file():
                            item.unlink()
                            deleted_files += 1
                            self.logger.debug(f"Deleted temp file: {item.name}")
                        elif item.is_dir():
                            shutil.rmtree(item)
                            deleted_folders += 1
                            self.logger.debug(f"Deleted temp folder: {item.name}")
                    except Exception as e:
                        self.logger.warning(f"Failed to delete {item}: {str(e)}")
                
                self.logger.info(f"Cleared temp/uploads: {deleted_files} files, {deleted_folders} folders")
            else:
                self.logger.debug("temp/uploads folder does not exist")
        
        except Exception as e:
            self.logger.error(f"Error clearing temp/uploads: {str(e)}")
        
        return {"files": deleted_files, "folders": deleted_folders}
    
    def clear_all_uploads(self, keep_recent_temp_hours: Optional[int] = None) -> Dict[str, any]:
        """
        Clear both uploaded_files and temp/uploads folders.
        
        Args:
            keep_recent_temp_hours: If specified, only delete temp files older than this many hours
        
        Returns:
            Dict with cleanup summary
        """
        self.logger.info("Starting upload folders cleanup")
        
        uploaded_files_result = self.clear_uploaded_files()
        temp_uploads_result = self.clear_temp_uploads(keep_recent_hours=keep_recent_temp_hours)
        
        total_deleted = (
            uploaded_files_result["files"] + 
            uploaded_files_result["folders"] +
            temp_uploads_result["files"] + 
            temp_uploads_result["folders"]
        )
        
        result = {
            "success": True,
            "uploaded_files": uploaded_files_result,
            "temp_uploads": temp_uploads_result,
            "total_items_deleted": total_deleted
        }
        
        self.logger.info(f"Cleanup completed: {total_deleted} total items deleted")
        return result
    
    def get_folder_sizes(self) -> Dict[str, Dict[str, any]]:
        """
        Get size information for upload folders.
        
        Returns:
            Dict with folder statistics
        """
        def get_folder_stats(folder_path: Path) -> Dict[str, any]:
            """Calculate folder statistics."""
            if not folder_path.exists():
                return {"exists": False, "size_bytes": 0, "file_count": 0}
            
            total_size = 0
            file_count = 0
            
            for item in folder_path.rglob('*'):
                if item.is_file():
                    total_size += item.stat().st_size
                    file_count += 1
            
            return {
                "exists": True,
                "size_bytes": total_size,
                "size_mb": round(total_size / (1024 * 1024), 2),
                "file_count": file_count
            }
        
        return {
            "uploaded_files": get_folder_stats(self.uploaded_files_folder),
            "temp_uploads": get_folder_stats(self.temp_uploads_folder)
        }
