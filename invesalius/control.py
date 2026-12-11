# --------------------------------------------------------------------------
# Software:     InVesalius - Software de Reconstrucao 3D de Imagens Medicas
# Copyright:    (C) 2001  Centro de Pesquisas Renato Archer
# Homepage:     http://www.softwarepublico.gov.br
# Contact:      invesalius@cti.gov.br
# License:      GNU - GPL 2 (LICENSE.txt/LICENCA.txt)
# --------------------------------------------------------------------------
#    Este programa e software livre; voce pode redistribui-lo e/ou
#    modifica-lo sob os termos da Licenca Publica Geral GNU, conforme
#    publicada pela Free Software Foundation; de acordo com a versao 2
#    da Licenca.
#
#    Este programa eh distribuido na expectativa de ser util, mas SEM
#    QUALQUER GARANTIA; sem mesmo a garantia implicita de
#    COMERCIALIZACAO ou de ADEQUACAO A QUALQUER PROPOSITO EM
#    PARTICULAR. Consulte a Licenca Publica Geral GNU para obter mais
#    detalhes.
# --------------------------------------------------------------------------
import os
import plistlib
import subprocess
import sys
import tempfile
from typing import TYPE_CHECKING, List, Literal, Optional, Sequence, Tuple

import numpy as np
import wx

import invesalius.constants as const
import invesalius.data.imagedata_utils as image_utils
import invesalius.data.measures as measures
import invesalius.data.slice_ as sl
import invesalius.data.surface as srf
import invesalius.data.transformations as tr
import invesalius.data.volume as volume
import invesalius.data.voxel_orientation as voxel_orientation
import invesalius.data.vtk_utils as vtk_utils
import invesalius.gui.dialogs as dialog
import invesalius.gui.dialogs as dialogs
import invesalius.project as prj
import invesalius.reader.bitmap_reader as bmp
import invesalius.reader.dicom_reader as dcm
import invesalius.reader.others_reader as oth
import invesalius.session as ses
import invesalius.utils as utils
from invesalius import inv_paths, plugins
from invesalius.i18n import tr as _
from invesalius.pubsub import pub as Publisher
from invesalius.segmentation.deep_learning import segment

if TYPE_CHECKING:
    from pathlib import Path

    from invesalius.reader.dicom_grouper import DicomGroup


DEFAULT_THRESH_MODE = 0


class Controller:
    def __init__(self, frame):
        self.surface_manager = srf.SurfaceManager()
        self.volume = volume.Volume()
        self.plugin_manager = plugins.PluginManager()
        self.__bind_events()
        self.frame = frame
        self.progress_dialog = None
        self.cancel_import = False

        # Type of imported image:
        #
        # None, others and opened Project = 0
        # DICOM = 1
        # TIFF uCT = 2
        self.img_type = 0
        self.affine = np.identity(4)
        # Axis codes of the last DICOM matrix opened, see data/voxel_orientation.py
        self.matrix_axcodes = None

        self.measure_manager = measures.MeasurementManager()

        Publisher.sendMessage("Load Preferences")

        self.plugin_manager.find_plugins()

    def __bind_events(self) -> None:
        Publisher.subscribe(self.OnImportMedicalImages, "Import directory")
        Publisher.subscribe(self.OnImportGroup, "Import group")
        Publisher.subscribe(self.OnImportFolder, "Import folder")
        Publisher.subscribe(self.OnShowDialogImportDirectory, "Show import directory dialog")
        Publisher.subscribe(self.OnShowDialogImportOtherFiles, "Show import other files dialog")
        Publisher.subscribe(self.OnShowDialogOpenProject, "Show open project dialog")

        Publisher.subscribe(self.OnShowDialogSaveProject, "Show save dialog")

        Publisher.subscribe(self.LoadRaycastingPreset, "Load raycasting preset")
        Publisher.subscribe(self.SaveRaycastingPreset, "Save raycasting preset")
        Publisher.subscribe(self.OnOpenDicomGroup, "Open DICOM group")
        Publisher.subscribe(self.OnOpenBitmapFiles, "Open bitmap files")
        Publisher.subscribe(self.OnOpenOtherFiles, "Open other files")
        Publisher.subscribe(self.OnUpdateDicomLoad, "Update dicom load")
        Publisher.subscribe(self.OnUpdateBitmapLoad, "Update bitmap load")
        Publisher.subscribe(self.OnLoadImportPanel, "End dicom load")
        Publisher.subscribe(self.OnLoadImportBitmapPanel, "End bitmap load")
        Publisher.subscribe(self.OnCancelImport, "Cancel DICOM load")
        Publisher.subscribe(self.OnCancelImportBitmap, "Cancel bitmap load")

        Publisher.subscribe(self.OnShowImportMaskDialog, "Show import mask dialog")
        Publisher.subscribe(self.OnImportMaskNifti, "Import Nifti mask")
        Publisher.subscribe(self.OnShowExportMaskDialog, "Show export mask dialog")
        Publisher.subscribe(self.OnExportMaskNifti, "Export masks to nifti")

        Publisher.subscribe(self.OnShowDialogCloseProject, "Close Project")
        Publisher.subscribe(self.OnOpenProject, "Open project")
        Publisher.subscribe(self.OnOpenRecentProject, "Open recent project")
        Publisher.subscribe(self.OnShowBitmapFile, "Show bitmap dialog")

        Publisher.subscribe(self.ShowBooleanOpDialog, "Show boolean dialog")

        Publisher.subscribe(self.ApplyReorientation, "Apply reorientation")

        Publisher.subscribe(self.SetBitmapSpacing, "Set bitmap spacing")

        Publisher.subscribe(self.OnSaveProject, "Save project")

        Publisher.subscribe(self.create_project_from_matrix, "Create project from matrix")

        Publisher.subscribe(self.show_mask_preview, "Show mask preview")

        Publisher.subscribe(self.enable_mask_preview, "Enable mask 3D preview")
        Publisher.subscribe(self.disable_mask_preview, "Disable mask 3D preview")
        Publisher.subscribe(self.update_mask_preview, "Update mask 3D preview")

        Publisher.subscribe(self.LoadProject, "Load project data")

        # for call cranioplasty implant by command line
        Publisher.subscribe(segment.run_cranioplasty_implant, "Create implant for cranioplasty")

    def SetBitmapSpacing(self, spacing: Tuple[float, float, float]) -> None:
        proj = prj.Project()
        proj.spacing = spacing

    def OnCancelImport(self) -> None:
        # Note: Do NOT send "Hide import panel" here. During a scan-phase cancel,
        # the Import pane was never shown, so touching the AUI manager while the
        # progress dialog is still alive causes macOS to grey out the sidebar.
        # The DICOM thumbnail panel's Cancel button (import_panel.py) sends
        # "Hide import panel" directly when it actually needs to close.
        Publisher.sendMessage("End busy cursor")
        Publisher.sendMessage("Enable style", style=const.STATE_DEFAULT)

    def OnCancelImportBitmap(self) -> None:
        # self.cancel_import = True
        Publisher.sendMessage("Hide import bitmap panel")
        Publisher.sendMessage("End busy cursor")
        Publisher.sendMessage("Enable style", style=const.STATE_DEFAULT)

    ###########################
    ###########################

    def OnShowDialogImportDirectory(self) -> None:
        self.ShowDialogImportDirectory()

    def OnShowDialogImportOtherFiles(self, id_type: wx.WindowIDRef) -> None:
        self.ShowDialogImportOtherFiles(id_type)

    def OnShowDialogOpenProject(self) -> None:
        self.ShowDialogOpenProject()

    def OnShowDialogSaveProject(self, save_as: bool) -> None:
        self.ShowDialogSaveProject(save_as)

    def OnShowDialogCloseProject(self) -> None:
        self.ShowDialogCloseProject()

    def OnShowBitmapFile(self) -> None:
        self.ShowDialogImportBitmapFile()

    ###########################

    def ShowDialogImportBitmapFile(self) -> None:
        # Offer to save current project if necessary
        session = ses.Session()
        project_status = session.GetConfig("project_status")
        if (
            project_status == const.PROJECT_STATUS_NEW
            or project_status == const.PROJECT_STATUS_CHANGED
        ):
            project_path = session.GetState("project_path")
            filename = project_path[1]

            answer = dialog.SaveChangesDialog2(filename)
            if answer:
                self.ShowDialogSaveProject()
            self.CloseProject()
            # Publisher.sendMessage("Enable state project", state=False)
            Publisher.sendMessage("Set project name")
            Publisher.sendMessage("Stop Config Recording")
            Publisher.sendMessage("Enable style", style=const.STATE_DEFAULT)

        # Import TIFF, BMP, JPEG or PNG
        dirpath = dialog.ShowImportBitmapDirDialog(self.frame)

        if dirpath and not os.listdir(dirpath):
            dialog.ImportEmptyDirectory(dirpath)
        elif dirpath:
            self.StartImportBitmapPanel(dirpath)
        #    Publisher.sendMessage("Load data to import panel", dirpath)

    def ShowDialogImportDirectory(self) -> None:
        # Offer to save current project if necessary
        session = ses.Session()
        project_status = session.GetConfig("project_status")
        if (
            project_status == const.PROJECT_STATUS_NEW
            or project_status == const.PROJECT_STATUS_CHANGED
        ):
            project_path = session.GetState("project_path")
            filename = project_path[1]

            answer = dialog.SaveChangesDialog2(filename)
            if answer:
                self.ShowDialogSaveProject()
            self.CloseProject()
            # Publisher.sendMessage("Enable state project", state=False)
            Publisher.sendMessage("Set project name")
            Publisher.sendMessage("Stop Config Recording")
            Publisher.sendMessage("Enable style", style=const.STATE_DEFAULT)
        # Import project
        dirpath = dialog.ShowImportDirDialog(self.frame)
        if dirpath and not os.listdir(dirpath):
            dialog.ImportEmptyDirectory(dirpath)
        elif dirpath:
            Publisher.sendMessage("Hide import network panel")
            self.StartImportPanel(dirpath)

    def ShowDialogImportOtherFiles(self, id_type: wx.WindowIDRef) -> None:
        # Offer to save current project if necessary
        session = ses.Session()
        project_status = session.GetConfig("project_status")
        if (
            project_status == const.PROJECT_STATUS_NEW
            or project_status == const.PROJECT_STATUS_CHANGED
        ):
            project_path = session.GetState("project_path")
            filename = project_path[1]

            answer = dialog.SaveChangesDialog2(filename)
            if answer:
                self.ShowDialogSaveProject()
            self.CloseProject()
            # Publisher.sendMessage("Enable state project", state=False)
            Publisher.sendMessage("Set project name")
            Publisher.sendMessage("Stop Config Recording")
            Publisher.sendMessage("Enable style", style=const.STATE_DEFAULT)

        if id_type == const.ID_NIFTI_IMPORT:
            filepath = dialog.ShowImportOtherFilesDialog(
                id_type,
                msg=_("Import NIfTI / MGH / MGZ image"),
                wildcard=dialog.WILDCARD_VOLUME,
            )
        else:
            filepath = dialog.ShowImportOtherFilesDialog(id_type)
        Publisher.sendMessage("Open other files", filepath=filepath)

    def OnShowImportMaskDialog(self) -> None:
        # Re-use the existing file dialog for NIfTI with a custom message
        filepath = dialog.ShowImportOtherFilesDialog(
            const.ID_NIFTI_IMPORT, msg=_("Import NIfTI Mask")
        )
        if filepath:
            Publisher.sendMessage("Import Nifti mask", filepath=filepath)

    def OnImportMaskNifti(self, filepath: "str | bytes") -> None:
        progress = dialogs.MaskProgressDialog(_("Importing Mask"))
        
        try:
            # Stage 1: Reading file (0-20%)
            if not progress.Update(0, _("Reading NIfTI file...")):
                return
            
            if isinstance(filepath, bytes):
                filepath = filepath.decode("utf-8")

            import invesalius.reader.others_reader as oth
            from invesalius.reader.nifti_utils import check_is_mask, validate_mask_compatibility

            img = oth.ReadOthers(filepath)
            if img is False:
                raise Exception(_("Failed to read NIfTI file."))

            # Check for cancellation after reading
            if progress.WasCancelled():
                return

            # Stage 2: Validating (20-40%)
            if not progress.Update(20, _("Validating mask compatibility...")):
                return

            # Ensure a volume is loaded before importing a mask
            if self.Slice.matrix is None:
                raise ValueError(
                    _("No volume loaded. Please load a volume before importing a mask.")
                )

            # Preserve original dtype; avoid forcing float64 conversion
            data = np.asarray(img.dataobj)

            # Validate dimensions match the current project volume
            proj_shape = self.Slice.matrix.shape[::-1]
            validate_mask_compatibility(data.shape, proj_shape)

            # Check for cancellation after validation
            if progress.WasCancelled():
                return

            # Stage 3: Converting (40-60%)
            if not progress.Update(40, _("Converting to binary mask...")):
                return

            # Convert and normalize to binary label map (0/255 uint8)
            mask_data = check_is_mask(data)

            # Check for cancellation after conversion
            if progress.WasCancelled():
                return

            # Stage 4: Transforming (60-80%)
            if not progress.Update(60, _("Transforming coordinate system...")):
                return

            # Match InVesalius internal (axial) coordinate layout (ZYX flipped)
            mask_data = np.ascontiguousarray(np.fliplr(np.swapaxes(mask_data, 0, 2)))

            # Check for cancellation after transformation
            if progress.WasCancelled():
                return

            # Stage 5: Applying to project (80-100%)
            if not progress.Update(80, _("Applying mask to project...")):
                return

            name = os.path.splitext(os.path.basename(filepath))[0]
            # Label-map threshold: strict 0-255 range for binary mask
            thresh = (0, 255)
            colour = const.MASK_COLOUR[len(prj.Project().mask_dict) % len(const.MASK_COLOUR)]

            Publisher.sendMessage("Create new mask", mask_name=name, thresh=thresh, colour=colour)

            mask = self.Slice.current_mask
            if mask:
                # Mask matrix has shape (Z+1, Y+1, X+1) with padding at index 0. Re-assign correctly.
                mask.matrix[1:, 1:, 1:] = mask_data
                mask.was_edited = True
                # Trigger full volume re-render for mask overlay
                mask.modified(all_volume=True)
                # Discard stale buffers and refresh 2D slice viewers
                for buffer_ in self.Slice.buffer_slices.values():
                    buffer_.discard_vtk_mask()
                    buffer_.discard_mask()
                Publisher.sendMessage("Reload actual slice")

            # Final update (100%)
            progress.Update(100, _("Import complete!"))

            Publisher.sendMessage(
                "Update status text in GUI", label=_("Mask imported successfully.")
            )

        except Exception as e:
            dialogs.ErrorMessageBox(None, _("Error importing mask"), str(e)).ShowModal()
        finally:
            progress.Close()

    def OnShowExportMaskDialog(self, mask_indexes: list) -> None:
        if not mask_indexes:
            return

        project = prj.Project()
        if len(mask_indexes) == 1:
            mask = project.GetMask(mask_indexes[0])
            default_file = f"{mask.name}.nii.gz" if mask else "mask.nii.gz"
        else:
            default_file = "masks.nii.gz"

        dlg = wx.FileDialog(
            None,
            _("Export Mask as NIfTI"),
            defaultFile=default_file,
            wildcard=dialogs.WILDCARD_NIFTI,
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        )

        if dlg.ShowModal() == wx.ID_OK:
            filepath = dlg.GetPath()
            if isinstance(filepath, bytes):
                filepath = filepath.decode("utf-8")

            if not (filepath.endswith(".nii") or filepath.endswith(".nii.gz")):
                filepath += ".nii.gz"
            Publisher.sendMessage(
                "Export masks to nifti", mask_indexes=mask_indexes, filepath=filepath
            )
        dlg.Destroy()

    def OnExportMaskNifti(self, mask_indexes: list, filepath: "str | bytes") -> None:
        progress = dialogs.MaskProgressDialog(_("Exporting Mask"))
        
        try:
            import nibabel as nib

            project = prj.Project()
            total_masks = len(mask_indexes)
            
            for idx, index in enumerate(mask_indexes):
                # Calculate progress for this mask (divide 100% by number of masks)
                base_progress = int((idx / total_masks) * 100)
                stage_increment = int(100 / total_masks / 3)  # 3 stages per mask
                
                mask = project.GetMask(index)
                if not mask:
                    continue

                # Check for cancellation before processing each mask
                if progress.WasCancelled():
                    return

                # Stage 1: Extracting matrix
                msg = _("Extracting mask matrix ({}/{})...").format(idx + 1, total_masks)
                if not progress.Update(base_progress, msg):
                    return

                # Ensure all slices have threshold data (lazy threshold only generates visited slices)
                self.Slice.do_threshold_to_all_slices(mask)
                # Strip 1-pixel padding from InVesalius mask matrix (padding is only at index 0)
                mask_matrix = mask.matrix[1:, 1:, 1:]

                # Check for cancellation after extraction
                if progress.WasCancelled():
                    return

                # Stage 2: Converting format
                msg = _("Converting to NIfTI format ({}/{})...").format(idx + 1, total_masks)
                if not progress.Update(base_progress + stage_increment, msg):
                    return

                # Axis transform to NIfTI layout and cast to uint8
                export_data = np.ascontiguousarray(
                    np.swapaxes(np.fliplr(mask_matrix), 0, 2)
                ).astype(np.uint8)

                # Label-map enforcement: strict binary encoding (0=background, 255=mask)
                export_data[export_data > 0] = 255

                # Use identity affine to ensure RAS+ encoding; as_closest_canonical will be a no-op on reimport
                mask_nifti = nib.Nifti1Image(export_data, np.eye(4))
                mask_nifti.header.set_zooms(self.Slice.spacing)

                # Check for cancellation before saving
                if progress.WasCancelled():
                    return

                # Stage 3: Saving to file
                msg = _("Saving mask file ({}/{})...").format(idx + 1, total_masks)
                if not progress.Update(base_progress + stage_increment * 2, msg):
                    return

                # Save the NIfTI file cleanly without popping a dialog
                if len(mask_indexes) > 1:
                    # Append mask name if exporting multiple via loop
                    base_path = filepath.split(".nii")[0]
                    ext = ".nii" if filepath.endswith(".nii") else ".nii.gz"
                    save_path = f"{base_path}_{mask.name}{ext}"
                else:
                    save_path = filepath

                nib.save(mask_nifti, save_path)

            # Final update (100%)
            if not progress.WasCancelled():
                progress.Update(100, _("Export complete!"))

        except Exception as e:
            dialogs.ErrorMessageBox(None, _("Error exporting mask"), str(e)).ShowModal()
        finally:
            progress.Close()

    def ShowDialogOpenProject(self) -> None:
        # Offer to save current project if necessary
        session = ses.Session()
        project_status = session.GetConfig("project_status")
        if (
            project_status == const.PROJECT_STATUS_NEW
            or project_status == const.PROJECT_STATUS_CHANGED
        ):
            project_path = session.GetState("project_path")
            filename = project_path[1]

            answer = dialog.SaveChangesDialog2(filename)
            if answer:
                self.ShowDialogSaveProject()

        # Open project
        filepath = dialog.ShowOpenProjectDialog()
        if filepath:
            if not filepath.lower().endswith(".inv3"):
                dlg = dialogs.ErrorMessageBox(
                    None,
                    _("Invalid file type"),
                    _("Please select an InVesalius project file (.inv3)."),
                )
                dlg.ShowModal()
                dlg.Destroy()
                return
            if session.IsOpen():
                self.CloseProject()
            self.OpenProject(filepath)

    def ShowDialogSaveProject(self, saveas: bool = False) -> None:
        session = ses.Session()
        if saveas or session.temp_item:
            proj = prj.Project()
            filepath, compress = dialog.ShowSaveAsProjectDialog(proj.name)
            if not filepath:
                return
        else:
            proj = prj.Project()
            compress = proj.compress
            dirpath, filename = session.GetState("project_path")
            filepath = os.path.join(dirpath, filename)

        self.SaveProject(filepath, compress)

    def ShowDialogCloseProject(self) -> Optional[Literal[-1]]:
        session = ses.Session()
        project_status = session.GetConfig("project_status")
        if project_status == const.PROJECT_STATUS_CLOSED:
            return -1
        try:
            project_path = session.GetState("project_path")
            filename = project_path[1]
        except AttributeError:
            utils.debug("Project doesn't exist")
            filename = None

        if filename:
            if (
                project_status == const.PROJECT_STATUS_NEW
                or project_status == const.PROJECT_STATUS_CHANGED
            ):
                answer = dialog.SaveChangesDialog(filename, self.frame)
                if not answer:
                    utils.debug("Close without changes")
                    self.CloseProject()
                    Publisher.sendMessage("Enable state project", state=False)
                    Publisher.sendMessage("Set project name")
                    Publisher.sendMessage("Stop Config Recording")
                elif answer == 1:
                    self.ShowDialogSaveProject()
                    utils.debug("Save changes and close")
                    self.CloseProject()
                    Publisher.sendMessage("Enable state project", state=False)
                    Publisher.sendMessage("Set project name")
                    Publisher.sendMessage("Stop Config Recording")
                elif answer == -1:
                    utils.debug("Cancel")
            else:
                self.CloseProject()
                Publisher.sendMessage("Enable state project", state=False)
                Publisher.sendMessage("Set project name")
                Publisher.sendMessage("Stop Config Recording")

        else:
            Publisher.sendMessage("Stop Config Recording")

    ###########################
    def OnOpenProject(self, filepath: "str | Path") -> None:
        self.OpenProject(filepath)

    def OnOpenRecentProject(self, filepath: "str | Path") -> None:
        if os.path.exists(filepath):
            session = ses.Session()
            project_status = session.GetConfig("project_status")
            if (
                project_status == const.PROJECT_STATUS_NEW
                or project_status == const.PROJECT_STATUS_CHANGED
            ):
                project_path = session.GetState("project_path")
                filename = project_path[1]

                answer = dialog.SaveChangesDialog2(filename)
                if answer:
                    self.ShowDialogSaveProject()
            if session.IsOpen():
                self.CloseProject()
            wx.CallAfter(self.OpenProject, filepath)
        else:
            dialog.InexistentPath(filepath)

    def OpenProject(self, filepath: "str | Path") -> None:
        """
        Open a .inv3 project file with progress dialog and cancellation support.
        
        Args:
            filepath: Path to the .inv3 project file
        """
        from invesalius.gui import dialogs
        
        path = os.path.abspath(filepath)

        # Show busy cursor during loading (main window)
        Publisher.sendMessage("Begin busy cursor")
        
        # Create progress dialog (modal - cancel button remains clickable)
        progress_dlg = dialogs.ProjectLoadProgressDialog()
        
        try:
            proj = prj.Project()
            
            # Define progress callback
            def progress_callback(value, message):
                """Update progress dialog and check for cancellation."""
                return progress_dlg.Update(value, message)
            
            # Load project with progress updates
            result = proj.OpenPlistProject(path, progress_callback)
            
            # Check if loading was cancelled
            if result is False or progress_dlg.WasCancelled():
                progress_dlg.Close()
                
                # Clean up the partially loaded project
                proj.Close()
                
                # End busy cursor
                Publisher.sendMessage("End busy cursor")
                
                # Show cancellation message
                wx.MessageBox(
                    _("Project loading was cancelled."),
                    _("Load Cancelled"),
                    wx.OK | wx.ICON_INFORMATION
                )
                return
            
            # Update progress
            if not progress_dlg.Update(96, _("Initializing project...")):
                progress_dlg.Close()
                proj.Close()
                Publisher.sendMessage("End busy cursor")
                return
            
            proj.SetAcquisitionModality(proj.modality)
            self.Slice = sl.Slice()
            self.Slice._open_image_matrix(
                proj.matrix_filename, tuple(proj.matrix_shape), proj.matrix_dtype
            )

            self.Slice.window_level = proj.level
            self.Slice.window_width = proj.window
            if proj.affine:
                self.Slice.affine = np.asarray(proj.affine).reshape(4, 4)
            else:
                self.Slice.affine = np.identity(4)

            Publisher.sendMessage("Update threshold limits list", threshold_range=proj.threshold_range)

            # Update progress
            if not progress_dlg.Update(98, _("Loading project into interface...")):
                progress_dlg.Close()
                proj.Close()
                Publisher.sendMessage("End busy cursor")
                return

            self.LoadProject(end_busy_cursor=False)

            session = ses.Session()
            session.OpenProject(path)  # Use absolute path, not original filepath
            Publisher.sendMessage("Enable state project", state=True)
            
            # Complete - dialog will auto-hide at 100%
            progress_dlg.Update(100, _("Project loaded successfully!"))
            
            # End busy cursor after successful load
            Publisher.sendMessage("End busy cursor")
            
        except Exception as e:
            # Handle any errors during loading
            progress_dlg.Close()
            Publisher.sendMessage("End busy cursor")
            wx.MessageBox(
                _("Error loading project: {}").format(str(e)),
                _("Load Error"),
                wx.OK | wx.ICON_ERROR
            )
        finally:
            # Ensure progress dialog is closed
            if progress_dlg.dlg:
                progress_dlg.Close()

    def OnSaveProject(self, filepath: Optional["str | Path"]) -> None:
        self.SaveProject(filepath)

    def SaveProject(self, path: Optional["str | Path"] = None, compress: bool = False) -> None:
        dialog.ProgressBarHandler(self.frame, "Saving Project", "Initializing...", max_value=100)

        try:
            session = ses.Session()

            if path:
                dirpath, filename = os.path.split(path)
            else:
                dirpath, filename = session.GetState("project_path")

            if isinstance(filename, str):
                filename = utils.decode(filename, const.FS_ENCODE)

            # Update progress dialog
            Publisher.sendMessage(
                "Update Progress bar", value=30, msg="Preparing to save project..."
            )

            try:
                prj.Project().SavePlistProject(dirpath, filename, compress)
            except PermissionError as err:
                if wx.GetApp() is None:
                    print(
                        f"Error: Permission denied, you don't have permission to write at {dirpath}"
                    )
                else:
                    dlg = dialogs.ErrorMessageBox(
                        None,
                        "Save project error",
                        f"It was not possible to save because you don't have permission to write at {dirpath}\n{err}",
                    )
                    dlg.ShowModal()
                    dlg.Destroy()
            else:
                # Update progress dialog
                Publisher.sendMessage("Update Progress bar", value=70, msg="Saving project data...")

                session.SaveProject((dirpath, filename))

            # Update progress dialog
            Publisher.sendMessage(
                "Update Progress bar", value=100, msg="Project saved successfully!"
            )

        except Exception as e:
            wx.MessageBox(f"Error: {e}", "Error", wx.OK | wx.ICON_ERROR)
            Publisher.sendMessage("Close Progress bar")
        finally:
            Publisher.sendMessage("Close Progress bar")

    def CloseProject(self) -> None:
        Publisher.sendMessage("Enable style", style=const.STATE_DEFAULT)
        Publisher.sendMessage("Stop navigation")
        Publisher.sendMessage("Close surface painting")
        Publisher.sendMessage("Hide content panel")
        Publisher.sendMessage("Close project data")

        if self.img_type == 1:
            Publisher.sendMessage("Show import panel in frame")

        if self.img_type == 2:
            Publisher.sendMessage("Show import bitmap panel in frame")

        proj = prj.Project()
        proj.Close()

        session = ses.Session()
        session.CloseProject()

        Publisher.sendMessage("Update status text in GUI", label=_("Ready"))

    ###########################

    def StartImportBitmapPanel(self, path: "str | Path") -> None:
        # retrieve DICOM files splited into groups
        reader = bmp.ProgressBitmapReader()
        reader.SetWindowEvent(self.frame)
        reader.SetDirectoryPath(path)
        Publisher.sendMessage("End busy cursor")
        Publisher.sendMessage("Enable style", style=const.STATE_DEFAULT)

    def StartImportPanel(self, path: "str | Path") -> None:
        # retrieve DICOM files split into groups
        reader = dcm.ProgressDicomReader()
        reader.SetWindowEvent(self.frame)
        reader.SetDirectoryPath(path)
        Publisher.sendMessage("End busy cursor")
        Publisher.sendMessage("Enable style", style=const.STATE_DEFAULT)

    def OnUpdateDicomLoad(self, data: Optional[Sequence[int]]) -> None:
        self.Progress(data, "Cancel DICOM load")

    def OnUpdateBitmapLoad(self, data: Optional[Sequence[int]]) -> None:
        self.Progress(data, "Cancel bitmap load")

    def Progress(self, data: Optional[Sequence[int]], cancel_msg: str = "Cancel DICOM load") -> None:
        if data:
            message = _("Loading file %d of %d ...") % (data[0], data[1])
            if not (self.progress_dialog):
                self.progress_dialog = vtk_utils.ProgressDialog(
                    parent=self.frame, maximum=data[1], abort=True, cancel_msg=cancel_msg
                )
            else:
                update_result = self.progress_dialog.Update(data[0], message)
                if not update_result:
                    self.progress_dialog.Close()
                    self.progress_dialog = None
                    Publisher.sendMessage("End busy cursor")
                    Publisher.sendMessage("Enable style", style=const.STATE_DEFAULT)
        else:
            # Is None if user canceled the load
            if self.progress_dialog is not None:
                self.progress_dialog.Close()
                self.progress_dialog = None

            Publisher.sendMessage("End busy cursor")
            Publisher.sendMessage("Enable style", style=const.STATE_DEFAULT)

    def OnLoadImportPanel(self, patient_series: Optional[List]) -> None:
        ok = self.LoadImportPanel(patient_series)
        if ok:
            Publisher.sendMessage("Show import panel")
            Publisher.sendMessage("Show import panel in frame")
            self.img_type = 1

    def OnLoadImportBitmapPanel(
        self, data: List[Tuple[bytes, str, str, int, int, str, str, wx.WindowIDRef]]
    ) -> None:
        ok = self.LoadImportBitmapPanel(data)
        if ok:
            Publisher.sendMessage("Show import bitmap panel in frame")
            self.img_type = 2
            # Publisher.sendMessage("Show import panel in invesalius.gui.frame") as frame

    def LoadImportBitmapPanel(
        self, data: List[Tuple[bytes, str, str, int, int, str, str, wx.WindowIDRef]]
    ) -> bool:
        # if patient_series and isinstance(patient_series, list):
        # Publisher.sendMessage("Load import panel", patient_series)
        # first_patient = patient_series[0]
        # Publisher.sendMessage("Load bitmap preview", first_patient)
        if data:
            Publisher.sendMessage("Load import bitmap panel", data=data)
            return True
        else:
            dialog.ImportInvalidFiles("Bitmap")
        return False

    def LoadImportPanel(self, patient_series: Optional[List]) -> bool:
        if patient_series and isinstance(patient_series, list):
            Publisher.sendMessage("Load import panel", dicom_groups=patient_series)
            first_patient = patient_series[0]
            Publisher.sendMessage("Load dicom preview", patient=first_patient)
            return True
        else:
            dialog.ImportInvalidFiles("DICOM")
        return False

    # ----------- to import by command line ---------------------------------------------------

    def OnImportMedicalImages(self, directory: str, use_gui: bool) -> None:
        self.ImportMedicalImages(directory, use_gui)

    def ImportMedicalImages(self, directory: str, gui: bool = True) -> None:
        patients_groups = dcm.GetDicomGroups(directory)
        name = directory.rpartition("\\")[-1].split(".")

        # Track whether this is a generic volume import (NIfTI/Analyze/PAR-REC)
        # so we can skip auto mask creation for those paths.
        is_other_files = False

        if len(patients_groups):
            # OPTION 1: DICOM
            group = dcm.SelectLargerDicomGroup(patients_groups)
            matrix, matrix_filename, dicom = self.OpenDicomGroup(group, 0, [0, 0], gui=gui)
            if matrix is None:
                return
            self.CreateDicomProject(dicom, matrix, matrix_filename)
        else:
            # OPTION 2: NIfTI, Analyze or PAR/REC
            is_other_files = True
            if name[-1] == "gz":
                name[1] = "nii.gz"

            suptype = ("hdr", "nii", "nii.gz", "par")
            filetype = name[1].lower()

            if filetype in suptype:
                group = oth.ReadOthers(directory)
            else:
                utils.debug("No medical images found on given directory")
                return

            if group:
                matrix, matrix_filename = self.OpenOtherFiles(group)
                self.CreateOtherProject(str(name[0]), matrix, matrix_filename)
            # OPTION 4: Nothing...

        self.LoadProject()
        Publisher.sendMessage("Enable state project", state=True)

    def OnImportGroup(self, group: "DicomGroup", use_gui: bool):
        self.ImportGroup(group, use_gui)

    def ImportGroup(self, group: "DicomGroup", gui: bool = True):
        matrix, matrix_filename, dicom = self.OpenDicomGroup(group, 0, [0, 0], gui=gui)
        if matrix is None:
            return
        self.CreateDicomProject(dicom, matrix, matrix_filename)

        self.LoadProject()
        Publisher.sendMessage("Enable state project", state=True)

    def OnImportFolder(self, folder):
        Publisher.sendMessage("Begin busy cursor")
        folder = os.path.abspath(folder)

        proj = prj.Project()
        proj.load_from_folder(folder)

        self.Slice = sl.Slice()
        self.Slice._open_image_matrix(
            proj.matrix_filename, tuple(proj.matrix_shape), proj.matrix_dtype
        )

        self.Slice.window_level = proj.level
        self.Slice.window_width = proj.window

        Publisher.sendMessage("Update threshold limits list", threshold_range=proj.threshold_range)

        filename = proj.name + ".inv3"
        filename = filename.replace("/", "")  # Fix problem case other/Skull_DICOM

        session = ses.Session()
        session.CreateProject(filename)

        self.LoadProject()

        Publisher.sendMessage("Enable state project", state=True)
        Publisher.sendMessage("End busy cursor")

    # -------------------------------------------------------------------------------------

    def LoadProject(self, create_default_mask=True, end_busy_cursor=True):
        proj = prj.Project()

        const.THRESHOLD_OUTVALUE = proj.threshold_range[0]
        const.THRESHOLD_INVALUE = proj.threshold_range[1]
        const.THRESHOLD_RANGE = proj.threshold_modes[_("Bone")]

        const.WINDOW_LEVEL[_("Default")] = (proj.window, proj.level)
        const.WINDOW_LEVEL[_("Manual")] = (proj.window, proj.level)

        self.Slice = sl.Slice()
        self.Slice.spacing = proj.spacing

        Publisher.sendMessage("Load slice to viewer", mask_dict=proj.mask_dict)

        Publisher.sendMessage("Load slice plane")

        Publisher.sendMessage(
            "Bright and contrast adjustment image", window=proj.window, level=proj.level
        )
        Publisher.sendMessage("Update window level value", window=proj.window, level=proj.level)

        Publisher.sendMessage("Set project name", proj_name=proj.name)
        Publisher.sendMessage("Load surface dict", surface_dict=proj.surface_dict)
        Publisher.sendMessage("Hide surface items", surface_dict=proj.surface_dict)
        self.LoadImagedataInfo()  # TODO: where do we insert this <<<?

        Publisher.sendMessage("Show content panel")
        Publisher.sendMessage("Update AUI")

        if len(proj.mask_dict):
            self.Slice.current_mask = None
            # mask_index = len(proj.mask_dict) - 1
            for key, m in proj.mask_dict.items():
                Publisher.sendMessage("Add mask", mask=m)
                if m.is_shown:
                    self.Slice.current_mask = m
                    visible_mask_idx = key
            if self.Slice.current_mask is not None:
                Publisher.sendMessage("Show mask", index=visible_mask_idx, value=True)
                Publisher.sendMessage("Change mask selected", index=visible_mask_idx)
        elif create_default_mask:
            mask_name = const.MASK_NAME_PATTERN % (1,)

            if proj.modality != "UNKNOWN":
                thresh = const.THRESHOLD_RANGE
            else:
                thresh = proj.threshold_range

            colour = const.MASK_COLOUR[0]
            Publisher.sendMessage(
                "Create new mask", mask_name=mask_name, thresh=thresh, colour=colour
            )

        Publisher.sendMessage(
            "Load measurement dict",
            measurement_dict=proj.measurement_dict,
            spacing=self.Slice.spacing,
        )

        Publisher.sendMessage(("Set scroll position", "AXIAL"), index=proj.matrix_shape[0] / 2)
        Publisher.sendMessage(("Set scroll position", "SAGITAL"), index=proj.matrix_shape[1] / 2)
        Publisher.sendMessage(("Set scroll position", "CORONAL"), index=proj.matrix_shape[2] / 2)

        # TODO: Check that this is needed with the new way of using affine
        #  now the affine should be at least the identity(4) and never None
        if self.Slice.affine is not None:
            Publisher.sendMessage("Enable Go-to-Coord", status=True)
        else:
            Publisher.sendMessage("Enable Go-to-Coord", status=False)

        from pathlib import Path

        outdir = tempfile.gettempdir()
        img_file = Path(outdir) / "proj_image.nii.gz"
        proj.export_project_to_nifti(img_file, save_masks=False)

        # End busy cursor only if it was started (not when using progress dialog)
        if end_busy_cursor:
            Publisher.sendMessage("End busy cursor")
        Publisher.sendMessage("Project loaded successfully")

    def CreateDicomProject(self, dicom, matrix, matrix_filename):
        name_to_const = {"AXIAL": const.AXIAL, "CORONAL": const.CORONAL, "SAGITTAL": const.SAGITAL}

        proj = prj.Project()
        proj.name = dicom.patient.name
        proj.modality = dicom.acquisition.modality
        proj.SetAcquisitionModality(dicom.acquisition.modality)
        proj.matrix_shape = matrix.shape
        proj.matrix_dtype = matrix.dtype.name
        proj.matrix_filename = matrix_filename
        # proj.imagedata = imagedata
        proj.dicom_sample = dicom
        proj.original_orientation = name_to_const[dicom.image.orientation_label]
        proj.patient_orientation = dicom.acquisition.patient_orientation
        proj.matrix_axcodes = self.matrix_axcodes
        # Forcing to Axial
        #  proj.original_orientation = const.AXIAL
        proj.window = float(dicom.image.window)
        proj.level = float(dicom.image.level)
        proj.threshold_range = int(matrix.min()), int(matrix.max())
        proj.spacing = self.Slice.spacing

        filename = proj.name + ".inv3"
        filename = filename.replace("/", "")  # Fix problem case other/Skull_DICOM

        session = ses.Session()
        session.CreateProject(filename)

    def CreateBitmapProject(self, bmp_data, rec_data, matrix, matrix_filename):
        name_to_const = {"AXIAL": const.AXIAL, "CORONAL": const.CORONAL, "SAGITTAL": const.SAGITAL}

        name = rec_data[0]
        orientation = rec_data[1]
        # sp_x = float(rec_data[2])
        # sp_y = float(rec_data[3])
        # sp_z = float(rec_data[4])
        # interval = int(rec_data[5])

        # bits = bmp_data.GetFirstPixelSize()
        # sx, sy = size = bmp_data.GetFirstBitmapSize()

        proj = prj.Project()
        proj.name = name
        proj.modality = "UNKNOWN"
        proj.SetAcquisitionModality(proj.modality)
        proj.matrix_shape = matrix.shape
        proj.matrix_dtype = matrix.dtype.name
        proj.matrix_filename = matrix_filename
        # proj.imagedata = imagedata
        # proj.dicom_sample = dicom

        proj.original_orientation = name_to_const[orientation.upper()]
        proj.matrix_axcodes = None
        proj.window = float(matrix.max())
        proj.level = float(matrix.max() / 4)

        proj.threshold_range = int(matrix.min()), int(matrix.max())
        # const.THRESHOLD_RANGE = proj.threshold_range

        proj.spacing = self.Slice.spacing

        filename = proj.name + ".inv3"
        filename = filename.replace("/", "")  # Fix problem case other/Skull_DICOM

        session = ses.Session()
        session.CreateProject(filename)

    def CreateOtherProject(self, name, matrix, matrix_filename):
        name_to_const = {"AXIAL": const.AXIAL, "CORONAL": const.CORONAL, "SAGITTAL": const.SAGITAL}

        proj = prj.Project()
        proj.name = name
        proj.modality = "MRI"
        proj.SetAcquisitionModality("MRI")
        proj.matrix_shape = matrix.shape
        proj.matrix_dtype = matrix.dtype.name
        proj.matrix_filename = matrix_filename

        # Orientation must be CORONAL in order to as_closes_canonical and
        # swap axis in img2memmap to work in a standardized way.
        # TODO: Create standard import image for all acquisition orientations
        orientation = "CORONAL"

        proj.original_orientation = name_to_const[orientation]
        proj.matrix_axcodes = voxel_orientation.NIFTI_AXCODES

        proj.window = self.Slice.window_width
        proj.level = self.Slice.window_level
        proj.threshold_range = int(matrix.min()), int(matrix.max())
        proj.spacing = self.Slice.spacing
        # TODO: Check that this is needed with the new way of using affine
        #  now the affine should be at least the identity(4) and never None
        if self.Slice.affine is not None:
            proj.affine = self.Slice.affine.tolist()

        filename = proj.name + ".inv3"
        filename = filename.replace("/", "")  # Fix problem case other/Skull_DICOM

        session = ses.Session()
        session.CreateProject(filename)

    def create_project_from_matrix(
        self,
        name,
        matrix,
        orientation="AXIAL",
        spacing=(1.0, 1.0, 1.0),
        modality="CT",
        window_width=None,
        window_level=None,
        new_instance=False,
    ):
        """
        Creates a new project from a Numpy 3D array.

        name: Name of the project.
        matrix: A Numpy 3D array. It only works with int16 arrays.
        spacing: The spacing between the center of the voxels in X, Y and Z direction.
        modality: Imaging modality.
        """
        if window_width is None:
            window_width = matrix.max() - matrix.min()
        if window_level is None:
            window_level = (matrix.max() + matrix.min()) // 2

        window_width = int(window_width)
        window_level = int(window_level)

        name_to_const = {"AXIAL": const.AXIAL, "CORONAL": const.CORONAL, "SAGITTAL": const.SAGITAL}

        if new_instance:
            self.start_new_inv_instance(
                matrix,
                name,
                spacing,
                modality,
                name_to_const[orientation],
                window_width,
                window_level,
            )
        else:
            # Verifying if there is a project open
            session = ses.Session()
            if session.IsOpen():
                Publisher.sendMessage("Close Project")
                Publisher.sendMessage("Disconnect tracker")

            # Check if user really closed the project, if not, stop project creation
            if session.IsOpen():
                return

            mmap_matrix = image_utils.array2memmap(matrix)

            self.Slice = sl.Slice()
            self.Slice.matrix = mmap_matrix
            self.Slice.matrix_filename = mmap_matrix.filename
            self.Slice.spacing = spacing

            self.Slice.window_width = window_width
            self.Slice.window_level = window_level

            proj = prj.Project()
            proj.name = name
            proj.modality = modality
            proj.SetAcquisitionModality(modality)
            proj.matrix_shape = matrix.shape
            proj.matrix_dtype = matrix.dtype.name
            proj.matrix_filename = self.Slice.matrix_filename
            proj.window = window_width
            proj.level = window_level

            proj.original_orientation = name_to_const[orientation]
            proj.matrix_axcodes = None

            proj.threshold_range = int(matrix.min()), int(matrix.max())
            proj.spacing = self.Slice.spacing

            Publisher.sendMessage(
                "Update threshold limits list", threshold_range=proj.threshold_range
            )

            filename = proj.name + ".inv3"
            filename = filename.replace("/", "")

            session.CreateProject(filename)

            self.LoadProject()
            Publisher.sendMessage("Enable state project", state=True)

    def OnOpenBitmapFiles(self, rec_data: Tuple[str, str, float, float, float, float]) -> None:
        bmp_data = bmp.BitmapData()

        if bmp_data.IsAllBitmapSameSize():
            matrix, matrix_filename = self.OpenBitmapFiles(bmp_data, rec_data)

            self.CreateBitmapProject(bmp_data, rec_data, matrix, matrix_filename)

            self.LoadProject()
            Publisher.sendMessage("Enable state project", state=True)
        else:
            dialogs.BitmapNotSameSize()

    def OpenBitmapFiles(
        self, bmp_data: "bmp.BitmapData", rec_data: Tuple[str, str, float, float, float, float]
    ):
        # name = rec_data[0]
        orientation = rec_data[1]
        sp_x = float(rec_data[2])
        sp_y = float(rec_data[3])
        sp_z = float(rec_data[4])
        interval = int(rec_data[5])

        interval += 1

        filelist = bmp_data.GetOnlyBitmapPath()[::interval]
        bits = bmp_data.GetFirstPixelSize()

        sx, sy = size = bmp_data.GetFirstBitmapSize()
        n_slices = len(filelist)
        resolution_percentage = utils.calculate_resizing_tofitmemory(
            int(sx), int(sy), n_slices, bits / 8
        )

        zspacing = sp_z * interval
        xyspacing = (sp_y, sp_x)

        if resolution_percentage < 1.0:
            re_dialog = dialog.ResizeImageDialog()
            re_dialog.SetValue(int(resolution_percentage * 100))
            re_dialog_value = re_dialog.ShowModal()
            re_dialog.Close()

            if re_dialog_value == wx.ID_OK:
                percentage = re_dialog.GetValue()
                resolution_percentage = percentage / 100.0
            else:
                return

        xyspacing = xyspacing[0] / resolution_percentage, xyspacing[1] / resolution_percentage

        self.matrix, scalar_range, self.filename = image_utils.bitmap2memmap(
            filelist, size, orientation, (sp_z, sp_y, sp_x), resolution_percentage
        )

        self.Slice = sl.Slice()
        self.Slice.matrix = self.matrix
        self.Slice.matrix_filename = self.filename

        if orientation == "AXIAL":
            self.Slice.spacing = xyspacing[0], xyspacing[1], zspacing
        elif orientation == "CORONAL":
            self.Slice.spacing = xyspacing[0], zspacing, xyspacing[1]
        elif orientation == "SAGITTAL":
            self.Slice.spacing = zspacing, xyspacing[1], xyspacing[0]

        self.Slice.window_level = float(self.matrix.max() / 4)
        self.Slice.window_width = float(self.matrix.max())

        scalar_range = int(self.matrix.min()), int(self.matrix.max())
        Publisher.sendMessage("Update threshold limits list", threshold_range=scalar_range)

        return self.matrix, self.filename  # , dicom

    def OnOpenDicomGroup(self, group, interval, file_range):
        dicom = group.GetDicomSample()
        samples_per_pixel = dicom.image.samples_per_pixel
        if samples_per_pixel == 3:
            dlg = wx.MessageDialog(
                wx.GetApp().GetTopWindow(),
                _(
                    "this is a rgb image, it's necessary to convert to grayscale to open on invesalius.\ndo you want to convert it to grayscale?"
                ),
                _("Confirm"),
                wx.YES_NO | wx.YES_DEFAULT | wx.ICON_QUESTION,
            )
            if dlg.ShowModal() != wx.ID_YES:
                return
        matrix, matrix_filename, dicom = self.OpenDicomGroup(group, interval, file_range, gui=True)
        if matrix is None:
            return
        self.CreateDicomProject(dicom, matrix, matrix_filename)
        self.LoadProject()
        Publisher.sendMessage("Enable state project", state=True)

    def OnOpenOtherFiles(self, filepath: bytes) -> None:
        filepath = utils.decode(filepath, const.FS_ENCODE)
        if (filepath) is not None:
            # Close existing project fully (removes VTK actors, clears masks,
            # surfaces, measurements via pubsub). Safe on fresh start.
            session = ses.Session()
            if session.IsOpen():
                self.CloseProject()

            name = os.path.basename(filepath).split(".")[0]
            group = oth.ReadOthers(filepath)
            if group:
                matrix, matrix_filename = self.OpenOtherFiles(group)
                self.CreateOtherProject(name, matrix, matrix_filename)
                self.LoadProject()

                Publisher.sendMessage("Enable state project", state=True)
            else:
                dialog.ImportInvalidFiles(ftype="Others")

    def OpenDicomGroup(
        self,
        dicom_group: "DicomGroup",
        interval: int,
        file_range: Optional[Sequence[int]],
        gui: bool = True,
    ):
        # Retrieve general DICOM headers
        dicom = dicom_group.GetDicomSample()

        # Create imagedata
        interval += 1
        filelist = dicom_group.GetFilenameList()[::interval]
        if not filelist:
            utils.debug("Not used the IPPSorter")
            filelist = [i.image.file for i in dicom_group.GetHandSortedList()[::interval]]

        if file_range is not None and file_range[0] is not None and file_range[1] > file_range[0]:
            filelist = filelist[file_range[0] : file_range[1] + 1]

        zspacing = dicom_group.zspacing * interval

        size = dicom.image.size
        bits = dicom.image.bits_allocad
        # sop_class_uid = dicom.acquisition.sop_class_uid
        xyspacing = dicom.image.spacing
        orientation = dicom.image.orientation_label
        # samples_per_pixel = dicom.image.samples_per_pixel

        wl = float(dicom.image.level)
        ww = float(dicom.image.window)

        # if sop_class_uid == "1.2.840.10008.5.1.4.1.1.7":  # Secondary Capture Image Storage
        #     use_dcmspacing = 1
        # else:
        #     use_dcmspacing = 0

        # imagedata = None

        if dicom.image.number_of_frames == 1:
            sx, sy = size
            n_slices = len(filelist)
            resolution_percentage = utils.calculate_resizing_tofitmemory(
                int(sx), int(sy), n_slices, bits / 8
            )

            if resolution_percentage < 1.0 and gui:
                re_dialog = dialog.ResizeImageDialog()
                re_dialog.SetValue(int(resolution_percentage * 100))
                re_dialog_value = re_dialog.ShowModal()
                re_dialog.Close()

                if re_dialog_value == wx.ID_OK:
                    percentage = re_dialog.GetValue()
                    resolution_percentage = percentage / 100.0
                else:
                    return

            xyspacing = xyspacing[0] / resolution_percentage, xyspacing[1] / resolution_percentage

            self.matrix, scalar_range, self.filename = image_utils.dcm2memmap(
                filelist, size, orientation, resolution_percentage
            )
            self.matrix_axcodes = voxel_orientation.from_dicom(
                dicom.acquisition.patient_orientation,
                orientation,
                image_utils.get_dicom_slice_direction(filelist),
            )

            if orientation == "AXIAL":
                spacing = xyspacing[0], xyspacing[1], zspacing
            elif orientation == "CORONAL":
                spacing = xyspacing[0], zspacing, xyspacing[1]
            elif orientation == "SAGITTAL":
                spacing = zspacing, xyspacing[1], xyspacing[0]
        else:
            self.matrix, scalar_range, spacing, self.filename = image_utils.dcmmf2memmap(
                filelist[0], orientation
            )
            # The order of the frames is not known
            self.matrix_axcodes = None

        self.Slice = sl.Slice()
        self.Slice.matrix = self.matrix
        self.Slice.matrix_filename = self.filename

        if gui and (spacing[0] == 0.0 or spacing[1] == 0.0 or spacing[2] == 0.0):
            sx, sy, sz = spacing
            dlg = dialogs.SetSpacingDialog(wx.GetApp().GetTopWindow(), sx, sy, sz)
            if dlg.ShowModal() == wx.ID_OK:
                spacing = dlg.spacing_new_x, dlg.spacing_new_y, dlg.spacing_new_z
            else:
                return None, None, None

        self.Slice.spacing = spacing

        # 1(a): Fix gantry tilt, if any
        tilt_value = dicom.acquisition.tilt
        if (tilt_value) and (gui):
            # Tell user gantry tilt and fix, according to answer
            message = _("Fix gantry tilt applying the degrees below")
            value = -1 * tilt_value
            tilt_value = dialog.ShowNumberDialog(message, value)
            image_utils.FixGantryTilt(self.matrix, self.Slice.spacing, tilt_value)
        elif (tilt_value) and not (gui):
            tilt_value = -1 * tilt_value
            image_utils.FixGantryTilt(self.matrix, self.Slice.spacing, tilt_value)

        self.Slice.window_level = wl
        self.Slice.window_width = ww

        scalar_range = int(self.matrix.min()), int(self.matrix.max())

        Publisher.sendMessage("Update threshold limits list", threshold_range=scalar_range)

        return self.matrix, self.filename, dicom

    def OpenOtherFiles(self, group):
        # Retreaving matrix from image data
        self.matrix, scalar_range, self.filename = image_utils.img2memmap(group)

        hdr = group.header
        hdr.set_data_dtype("int16")

        # Calculate the 2% and 98% percentile
        percentile_2 = np.percentile(self.matrix, 2)
        percentile_98 = np.percentile(self.matrix, 98)

        # define ww and wl based on 2-98 percentiles saturates
        # the high pixel intensities that usually cause the image to
        # and makes the brightness and contrast more similar across
        # different types of scanners
        # this solves the visualization issue only for MRIs imported with NIfTI, but not
        # with DICOM
        wl = float((percentile_2 + percentile_98) * 0.5)
        ww = float(percentile_98 - percentile_2)

        # Set wl and ww based on full scalar range. This causes some mri to be visualized
        # very dark due to presence of high pixel intensities
        # wl = float((scalar_range[0] + scalar_range[1]) * 0.5)
        # ww = float((scalar_range[1] - scalar_range[0]))

        self.Slice = sl.Slice()
        self.Slice.matrix = self.matrix
        self.Slice.matrix_filename = self.filename
        # even though the axes 0 and 2 are swapped when creating self.matrix
        # the spacing should be kept the original, as it is modified somewhere later
        # otherwise generate wrong results
        # also need to convert to float because original get_zooms return numpy.float32
        # which is unsupported by the plist for saving the project
        self.Slice.spacing = tuple([float(s) for s in hdr.get_zooms()])
        self.Slice.window_level = wl
        self.Slice.window_width = ww

        if group.affine.any():
            # remove scaling factor for non-unitary voxel dimensions
            scale, shear, angs, trans, persp = tr.decompose_matrix(group.affine)
            self.Slice.affine = np.linalg.inv(
                tr.compose_matrix(
                    scale=None, shear=shear, angles=angs, translate=trans, perspective=persp
                )
            )
        else:
            self.Slice.affine = None

        scalar_range = int(scalar_range[0]), int(scalar_range[1])

        Publisher.sendMessage("Update threshold limits list", threshold_range=scalar_range)

        return self.matrix, self.filename

    def LoadImagedataInfo(self):
        proj = prj.Project()

        thresh_modes = proj.threshold_modes.keys()
        thresh_modes = sorted(thresh_modes)
        default_threshold = const.THRESHOLD_PRESETS_INDEX
        if proj.mask_dict:
            keys = proj.mask_dict.keys()
            last = max(keys)
            (a, b) = proj.mask_dict[last].threshold_range
            default_threshold = [a, b]
            min_ = proj.threshold_range[0]
            max_ = proj.threshold_range[1]
            if default_threshold[0] < min_:
                default_threshold[0] = min_
            if default_threshold[1] > max_:
                default_threshold[1] = max_
            [a, b] = default_threshold
            default_threshold = (a, b)
        Publisher.sendMessage(
            "Set threshold modes", thresh_modes_names=thresh_modes, default_thresh=default_threshold
        )

    def LoadRaycastingPreset(self, preset_name):
        if preset_name != const.RAYCASTING_OFF_LABEL:
            if preset_name in const.RAYCASTING_FILES.keys():
                path = os.path.join(
                    inv_paths.RAYCASTING_PRESETS_DIRECTORY, const.RAYCASTING_FILES[preset_name]
                )
            else:
                path = os.path.join(inv_paths.RAYCASTING_PRESETS_DIRECTORY, preset_name + ".plist")
                if not os.path.isfile(path):
                    path = os.path.join(
                        inv_paths.USER_RAYCASTING_PRESETS_DIRECTORY, preset_name + ".plist"
                    )
            with open(path, "rb") as f:
                preset = plistlib.load(f, fmt=plistlib.FMT_XML)
            prj.Project().raycasting_preset = preset
            # Notify volume
            # TODO: Chamar grafico tb!
            Publisher.sendMessage("Update raycasting preset")
        else:
            prj.Project().raycasting_preset = 0
            Publisher.sendMessage("Update raycasting preset")

    def SaveRaycastingPreset(self, preset_name):
        preset = prj.Project().raycasting_preset
        preset["name"] = preset_name
        preset_dir = inv_paths.USER_RAYCASTING_PRESETS_DIRECTORY.joinpath(f"{preset_name}.plist")
        inv_paths.USER_RAYCASTING_PRESETS_DIRECTORY.mkdir(parents=True, exist_ok=True)
        with open(preset_dir, "w+b") as f:
            plistlib.dump(preset, f)

    def ShowBooleanOpDialog(self):
        dlg = dialogs.MaskBooleanDialog(prj.Project().mask_dict)
        dlg.Show()

    def ApplyReorientation(self):
        self.Slice.apply_reorientation()

    def start_new_inv_instance(
        self, image, name, spacing, modality, orientation, window_width, window_level
    ):
        p = prj.Project()
        project_folder = tempfile.mkdtemp()
        image_file = os.path.join(project_folder, "matrix.dat")
        image_mmap = image_utils.array2memmap(image, image_file)
        p.create_project_file(
            name,
            spacing,
            modality,
            orientation,
            window_width,
            window_level,
            image=image_mmap,
            folder=project_folder,
        )
        err_msg = ""
        try:
            sp = subprocess.Popen(
                [sys.executable, sys.argv[0], "--import-folder", project_folder],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=os.getcwd(),
            )
        except Exception as err:
            err_msg = str(err)
        else:
            try:
                if sp.wait(2):
                    err_msg = sp.stderr.read().decode("utf8")
                    sp.terminate()
            except subprocess.TimeoutExpired:
                pass

        if err_msg:
            dialog.MessageBox(
                None, "It was not possible to launch new instance of InVesalius3", err_msg
            )

    def show_mask_preview(self, index, flag=True):
        proj = prj.Project()
        mask = proj.mask_dict[index]
        self.Slice.do_threshold_to_all_slices(mask)
        mask.create_3d_preview()
        Publisher.sendMessage("Load mask preview", mask_3d_actor=mask.volume._actor, flag=flag)
        Publisher.sendMessage("Reload actual slice")

    def enable_mask_preview(self):
        ses.Session().mask_3d_preview = True
        mask = self.Slice.current_mask
        if mask is not None:
            self.Slice.do_threshold_to_all_slices(mask)
            mask.create_3d_preview()
            Publisher.sendMessage("Load mask preview", mask_3d_actor=mask.volume._actor, flag=True)
            Publisher.sendMessage("Render volume viewer")

    def disable_mask_preview(self):
        ses.Session().mask_3d_preview = False
        mask = self.Slice.current_mask
        if mask is not None:
            Publisher.sendMessage("Remove mask preview", mask_3d_actor=mask.volume._actor)
            Publisher.sendMessage("Render volume viewer")

    def update_mask_preview(self) -> None:
        mask = self.Slice.current_mask
        if mask is not None:
            mask._update_imagedata()
