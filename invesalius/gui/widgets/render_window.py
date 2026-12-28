# --------------------------------------------------------------------
# Software:     InVesalius - Software de Reconstrucao 3D de Imagens Medicas
# Copyright:    (C) 2001  Centro de Pesquisas Renato Archer
# Homepage:     http://www.softwarepublico.gov.br
# Contact:      invesalius@cti.gov.br
# License:      GNU - GPL 2 (LICENSE.txt/LICENCA.txt)
# --------------------------------------------------------------------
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
# --------------------------------------------------------------------
import sys

from vtkmodules.wx import wxVTKRenderWindowInteractor as vtk_widget


class wxVTKRenderWindowInteractor(vtk_widget.wxVTKRenderWindowInteractor):
    """The VTK widget for wx, with the right size on Retina screens."""

    def Render(self):
        if sys.platform == "darwin":
            # wx gives the size in points, but VTK needs pixels. On a Retina screen one point is
            # 2 x 2 pixels, so VTK would draw only the lower left quarter of the view.
            self.GetRenderWindow().SetSize(self.GetSize() * self.GetContentScaleFactor())
        super().Render()
