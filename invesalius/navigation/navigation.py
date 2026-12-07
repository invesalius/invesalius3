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

import queue
import threading
import time
from time import sleep

import numpy as np
import wx

import invesalius.constants as const
import invesalius.data.bases as db
import invesalius.data.coregistration as dcr
import invesalius.data.e_field as e_field
import invesalius.data.polydata_utils as pu
import invesalius.data.serial_port_connection as spc
import invesalius.data.slice_ as sl
import invesalius.data.tractography as dti
import invesalius.data.transformations as tr
import invesalius.data.vtk_utils as vtk_utils
import invesalius.project as prj
import invesalius.session as ses
from invesalius.data.markers.marker import MarkerType
from invesalius.data.visualization.mep_visualizer import MEPVisualizer
from invesalius.i18n import tr as _
from invesalius.navigation.eeg_electrodes import EEGElectrodeManager
from invesalius.navigation.image import Image
from invesalius.navigation.iterativeclosestpoint import IterativeClosestPoint
from invesalius.navigation.markers import MarkersControl
from invesalius.navigation.robot import Robots
from invesalius.navigation.tracker import Tracker
from invesalius.net.neuronavigation_api import NeuronavigationApi
from invesalius.net.pedal_connection import PedalConnector
from invesalius.pubsub import pub as Publisher
from invesalius.utils import Singleton


class NavigationHub(metaclass=Singleton):
    """
    Class to initialize and store references to navigation components.
    """

    def __init__(self, window=None):
        self.tracker = Tracker()
        self.image = Image()
        self.icp = IterativeClosestPoint()
        self.neuronavigation_api = NeuronavigationApi()
        self.pedal_connector = PedalConnector(self.neuronavigation_api, window)
        self.robots = Robots()
        self.navigation = Navigation(
            pedal_connector=self.pedal_connector,
            neuronavigation_api=self.neuronavigation_api,
        )

        session = ses.Session()
        n_coils = session.GetConfig("navigation", {}).get("n_coils", 1)

        # Initialize the robots based on number of coils config
        while len(self.robots.robots_by_id) < n_coils:
            robot = self.robots.AddRobot(
                tracker=self.tracker,
                navigation=self.navigation,
                icp=self.icp,
            )
            # Break when we have 2 robots
            if len(self.robots.robots_by_id) == 2:
                break
        self.eeg_electrodes = EEGElectrodeManager()
        self.markers = MarkersControl(navigation=self.navigation)
        self.mep_visualizer = MEPVisualizer()
        Publisher.sendMessage("Add navigation context to interactive shell")


class QueueCustom(queue.Queue):
    """
    A custom queue subclass that provides a :meth:`clear` method.
    https://stackoverflow.com/questions/6517953/clear-all-items-from-the-queue
    Modified to a LIFO Queue type (Last-in-first-out). Seems to make sense for the navigation
    threads, as the last added coordinate should be the first to be processed.
    In the first tests in a short run, seems to increase the coord queue size considerably,
    possibly limiting the queue size is good.
    """

    def clear(self):
        """
        Clears all items from the queue.
        """

        with self.mutex:
            unfinished = self.unfinished_tasks - len(self.queue)
            if unfinished <= 0:
                if unfinished < 0:
                    raise ValueError("task_done() called too many times")
                self.all_tasks_done.notify_all()
            self.unfinished_tasks = unfinished
            self.queue.clear()
            self.not_full.notify_all()


class UpdateNavigationScene(threading.Thread):
    def __init__(self, vis_queues, vis_components, event, sle, neuronavigation_api):
        """Class (threading) to update the navigation scene with all graphical elements.

        Sleep function in run method is used to avoid blocking GUI and more fluent, real-time navigation

        :param affine_vtk: Affine matrix in vtkMatrix4x4 instance to update objects position in 3D scene
        :type affine_vtk: vtkMatrix4x4
        :param visualization_queue: Queue instance that manage coordinates to be visualized
        :type visualization_queue: queue.Queue
        :param event: Threading event to coordinate when tasks as done and allow UI release
        :type event: threading.Event
        :param sle: Sleep pause in seconds
        :type sle: float
        :param neuronavigation_api: An API object for communicating the coil position.
        :type neuronavigation_api: invesalius.net.neuronavigation_api.NeuronavigationAPI
        """

        threading.Thread.__init__(self, name="UpdateScene")
        (
            self.serial_port_enabled,
            self.view_tracts,
            self.peel_loaded,
            self.e_field_loaded,
            self.plot_efield_vectors,
        ) = vis_components
        (
            self.coord_queue,
            self.serial_port_queue,
            self.tracts_queue,
            self.e_field_norms_queue,
            self.e_field_IDs_queue,
        ) = vis_queues
        self.sle = sle
        self.event = event
        self.neuronavigation_api = neuronavigation_api
        self.navigation = Navigation()
        self._last_render = 0.0
        self._render_interval = max(self.sle, 1.0 / 100.0)
        self._slice_render_interval = max(self.sle, 1.0 / 10.0)
        self._loop_sleep = max(self.sle, 1.0 / 120.0)
        self._last_pose_update = 0.0
        self._dispatch_ready_at = 0.0
        self._dispatch_pending = False
        self._last_slice_render = 0.0

    def _dispatch_updates(
        self,
        *,
        update_pose,
        render,
        slice_render,
        coord,
        probe_visible,
        head_visible,
        probe_coord,
        probe_m_img,
        coil_visible,
        main_coil,
        coords,
        m_imgs,
        tracts_payload,
        trigger_on,
        enorm_data,
    ):
        started_at = time.monotonic()
        try:
            if (
                self.view_tracts
                and self.navigation.e_field_loaded
                and main_coil == self.navigation.main_coil
            ):
                Publisher.sendMessage(
                    "Update tract seed based efield",
                    coord_tracts_queue=self.navigation.coord_tracts_queue,
                    fallback_m_img=m_imgs.get(main_coil, probe_m_img),
                    current_revision=self.navigation.e_field_revision,
                )
            if tracts_payload is not None:
                bundle, affine_vtk, coord_offset, coord_offset_w = tracts_payload
                Publisher.sendMessage("Remove tracts", coil_name=main_coil)
                Publisher.sendMessage(
                    "Update tracts",
                    coil_name=main_coil,
                    root=bundle,
                    affine_vtk=affine_vtk,
                    coord_offset=coord_offset,
                    coord_offset_w=coord_offset_w,
                )

            if trigger_on:
                Publisher.sendMessage("Create marker", marker_type=MarkerType.COIL_POSE)

            # Slice extraction and rendering share a cadence so pose updates do
            # not queue more slice work than the GUI can display.
            if slice_render and not self.navigation.dual_navigation:
                Publisher.sendMessage("Update slices position", position=coord[:3])

            if update_pose:
                Publisher.sendMessage("Set cross focal point", position=coord)
                Publisher.sendMessage(
                    "Update volume viewer pointer",
                    position=[coord[0], -coord[1], coord[2]],
                )

                if coil_visible:
                    Publisher.sendMessage("Update coil poses", m_imgs=m_imgs, coords=coords)
                    Publisher.sendMessage(
                        "Update coil pose",
                        m_img=m_imgs[main_coil],
                        coord=coords[main_coil],
                    )
                    Publisher.sendMessage(
                        "From Neuronavigation: Send coil pose",
                        coord=list(coords[main_coil]),
                    )
                    Publisher.sendMessage(
                        "Update object arrow matrix",
                        coil_name=main_coil,
                        m_img=m_imgs[main_coil],
                        coord=coords[main_coil],
                        flag=self.peel_loaded,
                    )

                    if self.navigation.e_field_loaded and main_coil == self.navigation.main_coil:
                        Publisher.sendMessage(
                            "Update point location for e-field calculation",
                            m_img=m_imgs[main_coil],
                            coord=coords[main_coil],
                            queue_IDs=self.e_field_IDs_queue,
                        )
                        if enorm_data is not None:
                            Publisher.sendMessage(
                                "Get enorm",
                                enorm_data=enorm_data,
                                plot_vector=self.plot_efield_vectors,
                                current_revision=self.navigation.e_field_revision,
                            )

                Publisher.sendMessage(
                    "Update probe pose",
                    m_img=probe_m_img,
                    coord=probe_coord,
                    probe_visible=probe_visible,
                    head_visible=head_visible,
                )

            if render:
                Publisher.sendMessage("Render volume viewer")
                if slice_render and not self.navigation.dual_navigation:
                    Publisher.sendMessage("Update slice viewer")
        finally:
            finished_at = time.monotonic()
            self._dispatch_ready_at = finished_at
            # Leave time for wx input and paint events when a frame overruns.
            if finished_at - started_at >= 1.0 / 30.0:
                self._dispatch_ready_at += 1.0 / 120.0
            self._dispatch_pending = False

    def run(self):
        while not self.event.is_set():
            try:
                coords, marker_visibilities, m_imgs = self.coord_queue.get_nowait()
            except queue.Empty:
                sleep(self._loop_sleep)
                continue

            probe_visible = marker_visibilities[0]
            main_coil = self.navigation.main_coil
            coil_visible = (
                any(marker_visibilities[2:]) and main_coil in coords and main_coil in m_imgs
            )
            track_this = main_coil if self.navigation.track_coil and coil_visible else "probe"
            # choose which object to track in slices and viewer_volume pointer
            coord = coords.get(track_this, None)
            if coord is None:
                self.coord_queue.task_done()
                continue

            # Remove probe, so that coords/m_imgs only contain coils
            probe_coord = coords.pop("probe")
            probe_m_img = m_imgs.pop("probe")

            # use of CallAfter is mandatory otherwise crashes the wx interface
            tracts_payload = None
            if self.view_tracts:
                try:
                    bundle, affine_vtk, coord_offset, coord_offset_w = (
                        self.tracts_queue.get_nowait()
                    )
                except queue.Empty:
                    pass
                else:
                    tracts_payload = (bundle, affine_vtk, coord_offset, coord_offset_w)
                    self.tracts_queue.task_done()

            trigger_on = False
            if self.serial_port_enabled:
                try:
                    trigger_on = self.serial_port_queue.get_nowait()
                except queue.Empty:
                    trigger_on = False
                else:
                    self.serial_port_queue.task_done()

            now = time.monotonic()
            update_pose = now - self._last_pose_update >= self._render_interval
            render = now - self._last_render >= self._render_interval
            slice_render = render and (now - self._last_slice_render >= self._slice_render_interval)
            if (
                not self._dispatch_pending
                and now >= self._dispatch_ready_at
                and (update_pose or render or tracts_payload is not None or trigger_on)
            ):
                enorm_data = None
                if update_pose and coil_visible and self.navigation.e_field_loaded:
                    try:
                        enorm_data = self.e_field_norms_queue.get_nowait()
                    except queue.Empty:
                        pass
                    else:
                        self.e_field_norms_queue.task_done()

                if update_pose:
                    self._last_pose_update = now
                if render:
                    self._last_render = now
                if slice_render:
                    self._last_slice_render = now
                self._dispatch_pending = True
                wx.CallAfter(
                    self._dispatch_updates,
                    update_pose=update_pose,
                    render=render,
                    slice_render=slice_render,
                    coord=coord,
                    probe_visible=probe_visible,
                    head_visible=marker_visibilities[1],
                    probe_coord=probe_coord,
                    probe_m_img=probe_m_img,
                    coil_visible=coil_visible,
                    main_coil=main_coil,
                    coords=coords,
                    m_imgs=m_imgs,
                    tracts_payload=tracts_payload,
                    trigger_on=trigger_on,
                    enorm_data=enorm_data,
                )

            self.coord_queue.task_done()

            sleep(self._loop_sleep)


class Navigation(metaclass=Singleton):
    def __init__(self, pedal_connector, neuronavigation_api):
        self.pedal_connector = pedal_connector
        self.neuronavigation_api = neuronavigation_api

        self.target = None
        self.n_coils = 1  # Tracker capacity, not the required number of selected coils.
        self.coil_registrations = {}
        self.track_coil = False
        self.probe_only = False
        self.main_coil = None  # Which coil to track with pointer
        self.dual_navigation = False
        self.dual_navigation_coils = ()
        self.m_change = None
        self.r_stylus = None
        # Coil transformations available to the robot after StartNavigation prepares them.
        self.obj_datas = {}

        self.all_fiducials = np.zeros((6, 6))
        self.event = threading.Event()
        self.coord_queue = QueueCustom(maxsize=1)
        self.object_at_target_queue = QueueCustom(maxsize=1)
        self.efield_queue = QueueCustom(maxsize=1)
        self.e_field_norms_queue = QueueCustom(maxsize=1)
        self.e_field_IDs_queue = QueueCustom(maxsize=1)
        # self.visualization_queue = QueueCustom(maxsize=1)
        self.serial_port_queue = QueueCustom(maxsize=1)
        self.coord_tracts_queue = QueueCustom(maxsize=1)
        self.tracts_queue = QueueCustom(maxsize=1)

        # Tracker parameters
        self.ref_mode_id = const.DEFAULT_REF_MODE

        self.e_field_loaded = False
        self.e_field_enabled = False
        self.plot_efield_vectors = False
        self.debug_efield_enorm = None
        self.e_field_revision = 0

        # Tractography parameters
        self.trk_inp = None
        self.trekker = None
        self.n_threads = None
        self.view_tracts = False
        self.peel_loaded = False
        self.enable_act = False
        self.act_data = None
        self.n_tracts = const.N_TRACTS

        # Sleep parameters
        session = ses.Session()
        sleep_nav = session.GetConfig("sleep_nav", const.SLEEP_NAVIGATION)
        self.sleep_nav = sleep_nav

        self.seed_offset = const.SEED_OFFSET
        self.seed_radius = const.SEED_RADIUS

        # Serial port
        self.serial_port_in_use = False
        self.com_port = None
        self.baud_rate = None
        self.serial_port_connection = None

        # During navigation
        self.lock_to_target = False
        self.coil_at_target = False
        self._coils_at_target = {}

        self.LoadConfig()

        self.__bind_events()

    def __bind_events(self):
        Publisher.subscribe(self.CoilAtTarget, "Coil at target")
        Publisher.subscribe(self.SetNoOfCoils, "Reset coil selection")
        Publisher.subscribe(self.SelectCoil, "Select coil")
        Publisher.subscribe(self.UpdateSerialPort, "Update serial port")
        Publisher.subscribe(self.TrackObject, "Track object")

    def SaveConfig(self, key=None, value=None):
        """
        Save either the whole state, or a specific key-value pair into navigation configuration
        """
        session = ses.Session()
        if key is None:  # Save the whole state
            state = {
                "selected_coils": list(self.coil_registrations),
                "n_coils": self.n_coils,
                "track_coil": self.track_coil,
                "dual_navigation": self.dual_navigation,
                "dual_navigation_coils": list(self.dual_navigation_coils),
            }
            if self.main_coil is not None:
                state["main_coil"] = self.main_coil
            if self.r_stylus is not None:
                state["r_stylus"] = self.r_stylus.tolist()
            session.SetConfig("navigation", state)

        elif value is not None:  # Save a specific state attribute
            state = session.GetConfig("navigation", {})
            state[key] = value
            session.SetConfig("navigation", state)

    def LoadConfig(self):
        session = ses.Session()
        state = session.GetConfig("navigation")

        # Get the dict of all coil_registrations saved to config file
        saved_coil_registrations = session.GetConfig("coil_registrations")

        if state is not None:
            self.main_coil = state.get("main_coil", None)
            self.n_coils = state.get("n_coils", 1)
            if self.n_coils == 1:
                self.main_coil = "default_coil"

            self.track_coil = state.get("track_coil", False)

            # Try to load selected_coils (the list of names of coils to use for navigation)
            if ("selected_coils" in state) and (saved_coil_registrations is not None):
                selected_coils = [
                    name for name in state["selected_coils"] if name in saved_coil_registrations
                ]
                if self.n_coils == 1 and selected_coils:
                    # The single-coil slot keeps its identity regardless of the
                    # registration's original name. Keep named library entries.
                    saved_main_coil = state.get("main_coil")
                    source_name = (
                        saved_main_coil if saved_main_coil in selected_coils else selected_coils[0]
                    )
                    if source_name != "default_coil":
                        saved_coil_registrations = dict(saved_coil_registrations)
                        saved_coil_registrations["default_coil"] = dict(
                            saved_coil_registrations[source_name]
                        )
                        session.SetConfig("coil_registrations", saved_coil_registrations)
                    selected_coils = ["default_coil"]
                    state = dict(state, selected_coils=selected_coils, main_coil="default_coil")
                    session.SetConfig("navigation", state)
                self.coil_registrations = {
                    coil_name: saved_coil_registrations[coil_name]
                    for coil_name in selected_coils
                    if coil_name in saved_coil_registrations
                }
                if self.coil_registrations and self.main_coil not in self.coil_registrations:
                    self.main_coil = next(iter(self.coil_registrations))

            self.dual_navigation_coils = tuple(state.get("dual_navigation_coils", ()))
            self.SetDualNavigation(
                state.get("dual_navigation", False),
                coil_names=self.dual_navigation_coils,
                notify=False,
            )

            # Try to load stylus orientation data
            if "r_stylus" in state:
                self.r_stylus = np.array(state["r_stylus"])

    def CoilSelectionDone(self):
        """Allow probe-only navigation or a coil subset within the tracker capacity."""
        return self.probe_only or 1 <= len(self.coil_registrations) <= self.n_coils

    def SetProbeOnly(self, enabled):
        self.probe_only = bool(enabled)
        if self.probe_only:
            self.TrackObject(False)
            if self.dual_navigation:
                self.SetDualNavigation(False)

    def CanUseDualNavigation(self):
        return not self.probe_only and self.CoilSelectionDone() and len(self.coil_registrations) > 1

    def GetDefaultDualNavigationCoils(self):
        coil_names = tuple(self.coil_registrations)
        if len(coil_names) != 2:
            return ()
        if self.main_coil in coil_names:
            other_coil = next(name for name in coil_names if name != self.main_coil)
            return self.main_coil, other_coil
        return coil_names

    def ValidateDualNavigationCoils(self, coil_names):
        coil_names = tuple(coil_names)
        return (
            len(coil_names) == 2
            and len(set(coil_names)) == 2
            and all(name in self.coil_registrations for name in coil_names)
        )

    def SetDualNavigation(self, enabled, coil_names=None, notify=True):
        if coil_names is None:
            coil_names = self.GetDefaultDualNavigationCoils() or self.dual_navigation_coils
        coil_names = tuple(coil_names)

        valid_coils = self.ValidateDualNavigationCoils(coil_names)
        enabled = bool(enabled) and self.CanUseDualNavigation() and valid_coils
        if notify and enabled != self.dual_navigation:
            if not self.event.is_set():
                Publisher.sendMessage("Stop navigation")
            Publisher.sendMessage("Unset all targets")
        self.dual_navigation = enabled
        if valid_coils:
            self.dual_navigation_coils = coil_names
        self.SaveConfig("dual_navigation", self.dual_navigation)
        self.SaveConfig("dual_navigation_coils", list(self.dual_navigation_coils))
        if notify:
            self.PublishDualNavigationState()
        return self.dual_navigation

    def PublishDualNavigationState(self, navigation_active=True):
        Publisher.sendMessage(
            "Dual navigation changed",
            enabled=self.dual_navigation and navigation_active,
            coil_names=self.dual_navigation_coils,
        )

    def SelectCoil(self, coil_name, coil_registration):
        # A changed registration invalidates the previously computed transformation.
        self.obj_datas.pop(coil_name, None)
        if coil_registration is not None:  # Add the coil to selection
            self.coil_registrations[coil_name] = coil_registration
        else:  # Remove the coil from selection
            self.coil_registrations.pop(coil_name, None)

        if self.main_coil not in self.coil_registrations:
            self._set_main_coil(next(iter(self.coil_registrations), None))

        if self.dual_navigation and (
            not self.CanUseDualNavigation()
            or not self.ValidateDualNavigationCoils(self.dual_navigation_coils)
        ):
            self.SetDualNavigation(False)

        self.SaveConfig()

    def CoilAtTarget(self, state, displacement, coil_name=None):
        coil_name = coil_name or self.main_coil
        self._coils_at_target[coil_name] = state
        if coil_name == self.main_coil:
            self.coil_at_target = state

    def ResetCoilAtTarget(self, coil_name):
        self._coils_at_target.pop(coil_name, None)
        if coil_name == self.main_coil:
            self.coil_at_target = False

    def SetTarget(self, marker):
        if marker.coil_name is not None and marker.coil_name != self.main_coil:
            return
        coord = marker.position + marker.orientation
        coord[1] = -coord[1]
        self.target = coord

    def UnsetTarget(self):
        self.target = None
        self.coil_at_target = False

    def UpdateNavSleep(self, sleep):
        self.sleep_nav = sleep
        # self.serial_port_connection.sleep_nav = sleep

    def UpdateSerialPort(self, serial_port_in_use, com_port=None, baud_rate=None):
        self.serial_port_in_use = serial_port_in_use
        self.com_port = com_port
        self.baud_rate = baud_rate

    def TrackObject(self, enabled=False):
        self.track_coil = enabled
        self.SaveConfig()

    def SetLockToTarget(self, value):
        self.lock_to_target = value

    def SetNoOfCoils(self, n_coils, clear_all=False):
        self.n_coils = n_coils
        self.SaveConfig("n_coils", n_coils)

        # Reset coil selection
        self.coil_registrations = {}
        self.obj_datas = {}
        self._coils_at_target.clear()
        self.coil_at_target = False
        self._set_main_coil(None)
        if self.dual_navigation:
            self.SetDualNavigation(False)
        self.SaveConfig()

    def _set_main_coil(self, coil_name):
        """Publish every runtime change to the main coil from one place."""
        if self.main_coil == coil_name:
            return
        self.main_coil = coil_name
        self.coil_at_target = self._coils_at_target.get(coil_name, False)
        self.MarkEfieldParametersChanged()
        Publisher.sendMessage("Main coil changed", coil_name=coil_name)

    def SetMainCoil(self, main_coil):
        self._set_main_coil(main_coil)
        self.SaveConfig("main_coil", main_coil)

        # Send the polydata of the main coil to the connection
        polydata = pu.LoadPolydata(self.coil_registrations[main_coil]["path"])
        self.neuronavigation_api.update_coil_mesh(polydata)
        Publisher.sendMessage("Update option main coil", done=True)

    def SetReferenceMode(self, value):
        self.ref_mode_id = value

    def GetReferenceMode(self):
        return self.ref_mode_id

    def UpdateFiducialRegistrationError(self, tracker, image):
        tracker_fiducials, tracker_fiducials_raw = tracker.GetTrackerFiducials()
        image_fiducials = image.GetImageFiducials()

        self.all_fiducials = np.vstack([image_fiducials, tracker_fiducials])

        self.fre = db.calculate_fre(
            tracker_fiducials_raw, self.all_fiducials, self.ref_mode_id, self.m_change
        )

    def GetFiducialRegistrationError(self, icp):
        fre = icp.icp_fre if icp.use_icp else self.fre
        return fre, fre <= const.FIDUCIAL_REGISTRATION_ERROR_THRESHOLD

    def PedalStateChanged(self, state):
        if not self.serial_port_in_use:
            return

        permission_to_stimulate = (
            self.lock_to_target and self.coil_at_target
        ) or not self.lock_to_target

        if state and permission_to_stimulate:
            self.serial_port_connection.SendPulse()

    def EstimateTrackerToInVTransformationMatrix(self, tracker, image):
        tracker_fiducials, tracker_fiducials_raw = tracker.GetTrackerFiducials()
        image_fiducials = image.GetImageFiducials()

        self.all_fiducials = np.vstack([image_fiducials, tracker_fiducials])

        self.m_change = tr.affine_matrix_from_points(
            self.all_fiducials[3:, :].T, self.all_fiducials[:3, :].T, shear=False, scale=False
        )

    def OnRecordStylusOrientation(self, coord_raw):
        if self.m_change is not None:
            m_probe = dcr.compute_marker_transformation(coord_raw, 0)

            # transform probe to reference system if dynamic ref_mode
            if self.ref_mode_id:
                up_trk = dcr.object_to_reference(coord_raw, m_probe)[:3, :3]
            else:
                up_trk = m_probe[:3, :3]

            # up_trk: orientation 'stylus pointing up along head' in tracker space
            # up_vtk: orientation 'stylus pointing up along head' in vtk space
            up_vtk = tr.euler_matrix(*np.radians([90.0, 0.0, 0.0]), axes="rxyz")[:3, :3]

            # Rotate 90 degrees around z-axis from trk system where stylus points in x-axis
            # to vtk-system where stylus points in y-axis
            R = tr.euler_matrix(*np.radians([0, 0, -90]), axes="rxyz")[:3, :3]

            # Reflect/flip the orientation in the vtk x-axis
            x_flip = np.eye(3)
            x_flip[0] = -x_flip[0]

            # Rotation from tracker to VTK coordinate system (apply x_flip to orient stylus with NIFTI file)
            self.r_stylus = x_flip @ up_vtk @ np.linalg.inv(R @ up_trk @ np.linalg.inv(R))
            # Save r_stylus to config file
            self.SaveConfig("r_stylus", self.r_stylus.tolist())
            return True
        else:
            return False

    def StartNavigation(self, tracker, icp, target_provider=None):
        # Publish new transformations only after all selected coils are prepared.
        self.obj_datas = {}

        # initialize jobs list
        jobs_list = []

        if self.event.is_set():
            self.event.clear()

        vis_components = [
            self.serial_port_in_use,
            self.view_tracts,
            self.peel_loaded,
            self.e_field_loaded,
            self.plot_efield_vectors,
        ]
        vis_queues = [
            self.coord_queue,
            self.serial_port_queue,
            self.tracts_queue,
            self.e_field_norms_queue,
            self.e_field_IDs_queue,
        ]

        if not self.CoilSelectionDone():
            wx.MessageBox(
                _("Select between 1 and {maximum} registered coils for navigation.").format(
                    maximum=self.n_coils
                ),
                _("InVesalius 3"),
            )
        else:
            # Pre-compute obj_datas: data/matrices for each coil to be used in coregistration
            # data is accessed from dict by coil name
            obj_datas = {}
            selected_coils = () if self.probe_only else self.coil_registrations
            for coil_name in selected_coils:
                if self.ref_mode_id:
                    coord_raw, marker_visibilities = tracker.TrackerCoordinates.GetCoordinates()
                else:
                    coord_raw = np.array([None])

                coil_registration = self.coil_registrations[coil_name]
                obj_id = coil_registration["obj_id"]

                # Check that the object index is in range of Tracker coordinates
                if obj_id >= coord_raw.shape[0]:
                    wx.MessageBox(
                        _(
                            f"Coil index {obj_id} for coil {coil_name} is out of range of current Tracker! Change the coil index in Preferences - TMS Coil tab"
                        ),
                        _("InVesalius 3"),
                    )
                    return

                # Pre-compute obj_datas: data/matrices for each coil to be used in coregistration
                obj_data = (obj_id,) + db.object_registration(
                    np.array(coil_registration["fiducials"]),
                    np.array(coil_registration["orientations"]),
                    coord_raw,
                    self.m_change,
                )
                obj_datas[coil_name] = obj_data

            self.obj_datas = obj_datas

            coreg_data = [self.m_change, self.r_stylus]

            queues = [
                self.coord_queue,
                self.coord_tracts_queue,
                self.object_at_target_queue,
                self.efield_queue,
            ]
            jobs_list.append(
                dcr.CoordinateCorregistrate(
                    self.ref_mode_id,
                    tracker,
                    coreg_data,
                    obj_datas,
                    self.view_tracts,
                    queues,
                    self.event,
                    self.sleep_nav,
                    tracker.tracker_id,
                    self.target,
                    icp,
                    self,
                    target_provider=target_provider,
                )
            )

            # TODO: Test the serial port thread
            if self.serial_port_in_use:
                self.serial_port_connection = spc.SerialPortConnection(
                    com_port=self.com_port,
                    baud_rate=self.baud_rate,
                    serial_port_queue=self.serial_port_queue,
                    event=self.event,
                    sleep_nav=self.sleep_nav,
                )
                if self.serial_port_connection.Connect():
                    # Only add to jobs_list if connection succeeded
                    jobs_list.append(self.serial_port_connection)
                else:
                    # Connection failed - show error and disable serial port
                    wx.MessageBox(
                        "Failed to connect to serial port. Navigation will continue without serial port support.",
                        "InVesalius 3",
                    )
                    self.serial_port_in_use = False

            if self.view_tracts:
                # initialize Trekker parameters
                slic = sl.Slice()
                affine, affine_vtk, img_shift = slic.get_world_to_invesalius_vtk_affine()

                Publisher.sendMessage("Update marker offset state", create=True)

                self.trk_inp = (
                    self.trekker,
                    affine,
                    self.seed_offset,
                    self.n_tracts,
                    self.seed_radius,
                    self.n_threads,
                    self.act_data,
                    affine_vtk,
                    img_shift,
                )
                # print("Appending the tract computation thread!")
                queues = [self.coord_tracts_queue, self.tracts_queue]
                if self.enable_act:
                    jobs_list.append(
                        dti.ComputeTractsACTThread(self.trk_inp, queues, self.event, self.sleep_nav)
                    )
                else:
                    jobs_list.append(
                        dti.ComputeTractsThread(self.trk_inp, queues, self.event, self.sleep_nav)
                    )

            if self.e_field_enabled:
                queues = [self.efield_queue, self.e_field_norms_queue, self.e_field_IDs_queue]
                jobs_list.append(
                    e_field.EFieldCalculationThread(
                        queues,
                        self.event,
                        2 * self.sleep_nav,
                        self.neuronavigation_api,
                        self.debug_efield_enorm,
                        self.plot_efield_vectors,
                        self,
                    )
                )

            jobs_list.append(
                UpdateNavigationScene(
                    vis_queues=vis_queues,
                    vis_components=vis_components,
                    event=self.event,
                    sle=self.sleep_nav,
                    neuronavigation_api=self.neuronavigation_api,
                )
            )

            Publisher.sendMessage("Navigation status", nav_status=True, vis_status=vis_components)

            for jobs in jobs_list:
                # jobs.daemon = True
                jobs.start()
                # del jobs

            self.pedal_connector.add_callback("navigation", self.PedalStateChanged)

    def StopNavigation(self):
        # Prevent target updates from using transformations from a previous navigation.
        self.obj_datas = {}
        self.event.set()

        self.pedal_connector.remove_callback("navigation")

        self.coord_queue.clear()
        self.coord_queue.join()

        if self.serial_port_connection is not None:
            self.serial_port_connection.join()

        if self.serial_port_in_use:
            self.serial_port_queue.clear()
            self.serial_port_queue.join()

        if self.view_tracts:
            self.coord_tracts_queue.clear()
            self.coord_tracts_queue.join()

            self.tracts_queue.clear()
            self.tracts_queue.join()

        for queue in (self.efield_queue, self.e_field_norms_queue, self.e_field_IDs_queue):
            queue.clear()
            queue.join()

        vis_components = [
            self.serial_port_in_use,
            self.view_tracts,
            self.peel_loaded,
            self.e_field_loaded,
            self.plot_efield_vectors,
        ]
        Publisher.sendMessage("Navigation status", nav_status=False, vis_status=vis_components)

    def MarkEfieldParametersChanged(self):
        self.e_field_revision += 1
