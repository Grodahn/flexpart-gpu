program shared_height_attribution_oracle
  ! Read the verified #266 envelope and call the pinned initializer and native transform.
  use par_mod, only: ga, r_air
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint, ipin, loutrestart
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, nxfield, ny, &
    nuvz, nwz, nz, nuvzmax, nwzmax, nzmax, ps, oro, tt2, td2, qvh, tth, height, akm, bkm, akz, bkz
  use verttransform_mod, only: verttransform_init, verttransform_ecmwf_heights
  use qvsat_mod, only: ew
  implicit none
  integer, parameter :: slot=1, x=44, y=0, levels=138
  character(len=1024) :: input_dir, output_file
  integer :: stream
  real :: surface_pressure
  real, allocatable :: u(:,:,:), v(:,:,:), w(:,:,:), pressure(:,:,:), rho(:,:,:)
  real, allocatable :: derivative(:,:,:), center_agl(:,:,:), interface_agl(:,:,:)

  call get_command_argument(1, input_dir)
  call get_command_argument(2, output_file)
  if (len_trim(input_dir)==0 .or. len_trim(output_file)==0) error stop 'missing argument'
  ideltas=1; nxshift=0; numbnests=0; nxmaxn=0; nymaxn=0
  ipin=0; loutrestart=-1
  path(3)=trim(input_dir)//'/'
  length(3)=len_trim(path(3))
  allocate(wfname(1))
  wfname(1)='1994102321/complete.grib'
  call gridcheck_ecmwf
  if (nxfield/=65 .or. nxmax/=65 .or. ny/=41 .or. nymax/=41 .or. &
      nuvz/=levels .or. nwz/=levels .or. nz/=levels .or. lprecint) error stop 'unexpected grid or layout'
  allocate(u(0:nxmax-1,0:nymax-1,nuvzmax), v(0:nxmax-1,0:nymax-1,nuvzmax), w(0:nxmax-1,0:nymax-1,nwzmax))
  allocate(pressure(0:nxmax-1,0:nymax-1,nuvzmax), rho(0:nxmax-1,0:nymax-1,nuvzmax), &
    derivative(0:nxmax-1,0:nymax-1,nzmax), center_agl(0:nxmax-1,0:nymax-1,nuvzmax), &
    interface_agl(0:nxmax-1,0:nymax-1,nuvzmax))
  call readwind_ecmwf(1,slot,u,v,w)
  call verttransform_init(slot)
  call verttransform_ecmwf_heights(nxmax-1,nymax-1,tt2(:,:,1,slot),td2(:,:,1,slot), &
    ps(:,:,1,slot),qvh(:,:,:,slot),tth(:,:,:,slot),pressure,rho,derivative,center_agl,interface_agl)

  surface_pressure=ps(x,y,1,slot)
  if (any(transfer(height(1:levels),[0],levels)/=transfer(center_agl(x,y,1:levels),[0],levels))) &
    error stop 'initializer profile differs from selected native column'
  open(newunit=stream,file=trim(output_file),status='new',access='stream',form='unformatted',action='write')
  write(stream) surface_pressure,oro(x,y),tt2(x,y,1,slot),td2(x,y,1,slot),ew(td2(x,y,1,slot),surface_pressure),r_air,ga
  write(stream) akm(1:levels),bkm(1:levels),akz(1:levels),bkz(1:levels), &
    tth(x,y,1:levels,slot),qvh(x,y,1:levels,slot),pressure(x,y,1:levels),center_agl(x,y,1:levels), &
    interface_agl(x,y,1:levels),height(1:levels)
  close(stream)
end program
